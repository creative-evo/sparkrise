"""asset 路由层共用依赖（39 个接口共享的三件事）。

1. **范围取自 ``request.state.auth``**，不接受 query/body 的 ``tenant_id``
2. **更新走 ``If-Match: <revision>``**，缺头 428，不匹配由仓储 CAS 抛 409
3. **写操作走 ``Idempotency-Key``**（或 body 的 ``command_id``）

抽在这里只因为 39 个路由都用到；**不是框架**，每个路由一眼能看出用了哪条。
"""

from __future__ import annotations

from typing import Any, Generic, TypeVar

from fastapi import Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncEngine

from sparkrise.common.contracts.errors import (
    DependencyUnavailableError,
    ForbiddenError,
    ReasonCode,
    UnauthenticatedError,
    ValidationError,
)
from sparkrise.common.storage import ObjectStoragePort, build_object_storage
from sparkrise.common.http_preconditions import (
    engine_of,
    if_match_optional,
    if_match_revision,
    parse_if_match_revision as _parse_revision,
)


T = TypeVar("T")


class Page(BaseModel, Generic[T]):
    """列表分页响应（`31` §1：``{items, next_cursor}``）。

    ## 为什么不给 ``total``

    `03` §2 原文「后端分页/统计；不把当前页长度当总数」。算真实总数要再扫
    一遍全表，与「分页是为了少读」自相矛盾；没有独立统计能力的接口
    直接省略该字段，而不是填当前页长度或 0。

    ## ``next_cursor is None`` 就是「没有下一页」

    不另给 ``has_more`` 布尔：两个字段表达同一件事，迟早会有一天对不上。

    游标是**不透明游标，前端不得解析或构造，只能原样回传**——
    自己拼游标会在服务端换排序键时静默错页。
    """

    model_config = ConfigDict(extra="forbid")

    items: list[T]
    next_cursor: str | None = None


class Scope:
    """当前请求的已核验范围。

    **全部来自 ``request.state.auth``**——`AC-04`「不信客户端自报角色」
    在 asset 侧同样成立：``tenant_id``/``library_id`` 若从 query 读，
    改一个参数就能读别家租户的素材库。
    """

    __slots__ = (
        "tenant_id",
        "account_id",
        "workspace_id",
        "library_id",
        "capabilities",
    )

    def __init__(
        self,
        tenant_id: str,
        account_id: str,
        workspace_id: str | None,
        library_id: str | None,
        capabilities: frozenset[str],
    ) -> None:
        self.tenant_id = tenant_id
        self.account_id = account_id
        self.workspace_id = workspace_id
        self.library_id = library_id
        self.capabilities = capabilities

    def require(self, cap: str) -> None:
        """能力校验。**读中间件注入的 capabilities，不按 UI 推断角色。**"""
        if str(cap) not in self.capabilities:
            raise ForbiddenError(
                message=f"需要能力 {cap}", reason=ReasonCode.AUTH_SCOPE_MISSING
            )


def current_scope(request: Request) -> Scope:
    """从认证中间件注入的 ``AuthState.actor`` 构造范围（防御式：缺字段一律 401，不 500）。"""
    auth = getattr(request.state, "auth", None)
    actor = getattr(auth, "actor", None)
    if actor is None:
        raise UnauthenticatedError(message="未登录")
    inner = getattr(actor, "scope", None)
    tenant_id = getattr(inner, "tenant_id", None)
    account_id = getattr(actor, "actor_id", None)
    if not tenant_id or not account_id:
        raise UnauthenticatedError(message="会话缺少租户上下文，请先选择租户")
    return Scope(
        tenant_id=str(tenant_id),
        account_id=str(account_id),
        workspace_id=getattr(inner, "workspace_id", None),
        library_id=getattr(inner, "library_id", None),
        capabilities=frozenset(getattr(actor, "capabilities", None) or ()),
    )


def workspace_of(scope: Scope) -> str:
    """写路径需要 ``workspace_id``（DDL 里 asset_* 全部 NOT NULL）。

    不能拿 tenant_id 顶替——两者是不同维度，混用会让工作区隔离失效。
    """
    if not scope.workspace_id:
        raise ValidationError(
            message="会话未选中工作区", reason=ReasonCode.VALIDATION_FAILED
        )
    return str(scope.workspace_id)


def resolve_library(explicit: str | None, scope: Scope) -> str:
    """库范围：显式 ``library_id`` query 优先，否则用会话里选中的库。

    **只用于定位对象**。真正防越权的是仓储里的 ``tenant_id = :t`` 条件——
    即使传别家的 library_id，也查不到行。
    """
    lib = explicit or scope.library_id
    if not lib:
        # 文案给用户看，必须是自然语言：下划线字段名会被前端「技术文案」层洗成泛化
        # 提示，用户不知道下一步该做什么（47 §449 缺陷 2）。
        raise ValidationError(
            message="尚未选择当前素材库，请先在「素材库」页选择或新建一个库后再试",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return str(lib)


def idempotency_key(request: Request, command_id: str | None = None) -> str:
    """幂等键：``Idempotency-Key`` 头优先，其次 body 的 ``command_id``。

    头优先是因为 body 里的 ``command_id`` 会进业务表，头不会留痕。
    """
    raw = request.headers.get("idempotency-key") or command_id
    if raw is None or not raw.strip():
        raise ValidationError(
            message="缺少 Idempotency-Key 请求头或 command_id",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    return raw.strip()[:150]


def not_implemented(what: str, needs: str) -> DependencyUnavailableError:
    """仓储缺少必要能力时明确报「未实现」。

    沿用 ``app/routers.py`` 的约定：**不返回空列表冒充「没有数据」**。
    503 + ``NOT_IMPLEMENTED`` 让前端知道是服务端能力未就绪，
    而不是「这个库里本来就什么都没有」。

    **message 面向用户，需要的内部能力附在括号里**（`UE-cap-01`）：
    原来的写法把「七阶段任务编排器（ParseTaskRepository 推进 + IndexVersion
    激活）」这类内部实现名直接怼到用户面前——用户看不懂、也不知道该做什么。
    现在先说「什么不可用、该找谁」，再保留 needs 供运维/研发定位。
    """
    return DependencyUnavailableError(
        message=(
            f"{what}暂不可用：依赖的服务尚未部署，请联系运维开通后重试"
            f"（需要：{needs}）"
        ),
        reason=ReasonCode.NOT_IMPLEMENTED,
    )


#: 进程级单例。见 ``storage_of`` 的说明。
_OBJECT_STORAGE: ObjectStoragePort | None = None


def storage_of(request: Request) -> ObjectStoragePort:
    """对象存储端口（`AS-08`/`AS-09`/`AS-27` 用）。

    ## 为什么缓存成进程级单例

    未配置密钥时 ``build_object_storage`` 会回落到 ``InMemoryObjectStorage``，
    它把对象存在**实例自己的字典**里。每请求新建一个实例，
    就会出现「AS-08 签的键，AS-09 校验时查不到对象」——本地开发直接断路。
    S3 实现本身无状态，缓存也无害。
    """
    global _OBJECT_STORAGE
    if _OBJECT_STORAGE is None:
        state = getattr(request.app.state, "sr", None)
        settings = getattr(state, "settings", None)
        if settings is None:
            raise DependencyUnavailableError(
                message="对象存储未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
            )
        _OBJECT_STORAGE = build_object_storage(settings)
    return _OBJECT_STORAGE


def reject_expressions(payload: Any, field: str) -> None:
    """拒绝 ``$`` 开头的键。

    ``$where``/``$expr`` 这类键是表达式注入的入口。本系统不做表达式求值，
    但把可疑结构存进库再被下游（脚本、导出模板）误用等于埋雷，
    所以写库前就拦住。
    """
    for key in _walk_keys(payload):
        if key.startswith("$"):
            raise ValidationError(
                message=f"{field} 不允许表达式键 {key}",
                reason=ReasonCode.VALIDATION_FAILED,
            )


def _walk_keys(node: Any) -> list[str]:
    if isinstance(node, dict):
        out: list[str] = []
        for k, v in node.items():
            out.append(str(k))
            out.extend(_walk_keys(v))
        return out
    if isinstance(node, list):
        out = []
        for item in node:
            out.extend(_walk_keys(item))
        return out
    return []
