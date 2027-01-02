"""两 realm 路由装配（`21` §3 / `24` §3）。

**单一 web 进程**，按路径前缀区分两个 realm：

| 前缀 | realm | 说明 |
| --- | --- | --- |
| ``/api/v1/{owner}/...`` | customer | 九模块客户接口 |
| ``/api/stream/...`` | customer | 客户 SSE |
| ``/brandvault/...`` | customer | 原六固定接口 |
| ``/public/...`` | customer | 无需登录的公开数据 |
| ``/callbacks/...`` | 无 | 平台/CDN 回调（自带签名校验，不走 session） |
| ``/admin-api/v1/...`` | console | 管理端接口 |
| ``/admin-api/stream/...`` | console | 管理端 SSE |
| ``/internal/metrics`` | 无 | 仅监控网 |

**重要**：这里只装配 router 与 realm 标记，**不生成假成功的空 handler**。
未实现的模块返回明确的 NOT_IMPLEMENTED，不返回空数组冒充「没有数据」。
"""

from __future__ import annotations

from fastapi import APIRouter, FastAPI, Request

from sparkrise.common.contracts.envelopes import ModuleName, Realm
from sparkrise.common.contracts.errors import (
    NotFoundError,
    ReasonCode,
    ValidationError,
)

#: 九个模块的公开路径前缀 → owner。
#: 顺序无关紧要，FastAPI 按声明顺序匹配，无前缀冲突。
MODULE_PREFIXES: dict[str, ModuleName] = {
    "account": ModuleName.ACCOUNT,
    "asset": ModuleName.ASSET,
    "plan": ModuleName.PLAN,
    "production": ModuleName.PRODUCTION,
    "distribution": ModuleName.DISTRIBUTION,
    "insight": ModuleName.INSIGHT,
    "viral": ModuleName.VIRAL,
    "ai": ModuleName.AI,
    "conversation": ModuleName.CONVERSATION,
}


def build_router() -> APIRouter:
    """构造主 router。各模块 router 由 S1 起逐步挂入。"""
    router = APIRouter()

    @router.get("/public/v1/site-profile", tags=["public"])
    async def public_site_profile() -> dict[str, str | None]:
        # PB-01 static fallback. Never expose the platform configuration or user data.
        return {"name": "SparkRise", "approved_logo_asset": None, "help": None,
                "contact": None, "maintenance_text": None}


    # ---------- 健康检查（不受 realm 限制）----------
    @router.get("/healthz", tags=["internal"], include_in_schema=False)
    async def healthz() -> dict[str, str]:
        """存活探针：只表示进程在跑，**不代表 DB/模型 ready**。

        `31` §612 明确「只能说明采样健康，不代表 DB/模型 ready」。
        """
        return {"status": "ok"}

    @router.get("/readyz", tags=["internal"], include_in_schema=False)
    async def readyz(request: Request) -> dict[str, str]:
        """本地必要资源可服务才200；进程启动完成不代表依赖可用。"""
        state = getattr(request.app.state, "sr", None)
        probe = getattr(state, "readiness", None)
        if state is None or not state.ready or probe is None or not await probe.is_ready():
            # 用 503 让负载均衡摘流量（03 §223 E0007）
            from sparkrise.common.contracts.errors import DependencyUnavailableError

            raise DependencyUnavailableError(
                message="尚未就绪", reason=ReasonCode.DEPENDENCY_TIMEOUT
            )
        return {"status": "ready"}

    # ---------- 监控网只读指标（`31` §17/§22，路由表头已声明）----------
    # 只有受审 Nginx 私网虚机（mTLS + metrics-proxy 用途 header）能到；
    # 三件校验在 internal_metrics 里做，公网/console 侧由 Nginx 直接 404。
    from sparkrise.app.internal_metrics import router as internal_metrics

    router.include_router(internal_metrics)

    # ---------- 已实现的模块路由 ----------
    # account 的认证路由（登录/登出/会话查询）
    from sparkrise.modules.account.api.routes.auth import router as account_auth
    from sparkrise.modules.account.api.routes.auth import (
        preauth_router as account_preauth,
    )

    router.include_router(account_auth)
    # preauth 挑战（`31` §52 GET /sessions）：**未登录可访问**，
    # 路径在 /api/v1/account/sessions（不是 /auth 子树）
    router.include_router(account_preauth)

    # account 业务路由（积分 / 流水 / 通知 / 策略 / 充值订单）
    # 覆盖 03 §2 的 AC-11 / AC-13 / AC-14 / AC-15 / AC-19 / AC-20 / AC-21
    from sparkrise.modules.account.api.routes.billing import router as account_billing

    router.include_router(account_billing)

    # account 管理端路由（console realm：/admin-api/v1，20 个 MG 接口）
    # 覆盖 03 §9.1 的 MG-01~MG-20；认证用 __Host-sr_admin，与客户域隔离
    from sparkrise.modules.account.api import admin_configurations, admin_operations
    from sparkrise.modules.account.api import admin_routes as account_admin

    for _admin_router in (
        account_admin.router,
        admin_operations.router,
        admin_configurations.router,
    ):
        router.include_router(_admin_router)

    # account 客户域路由：会话/上下文（AC-02~06）、工作空间（AC-08）、
    # 积分报价（AC-12）、邀请领取（AC-17）、改口令（AC-18）
    from sparkrise.modules.account.api.routes.credentials import (
        router as account_credentials,
    )
    from sparkrise.modules.account.api.routes.invitations import (
        router as account_invitations,
    )
    from sparkrise.modules.account.api.routes.memberships import (
        router as account_memberships,
    )
    from sparkrise.modules.account.api.routes.points_quotes import (
        router as account_quotes,
    )
    from sparkrise.modules.account.api.routes.registrations import (
        router as account_registrations,
    )
    from sparkrise.modules.account.api.routes.role_capabilities import (
        router as account_role_capabilities,
    )
    from sparkrise.modules.account.api.routes.session_context import (
        router as account_session_context,
    )
    from sparkrise.modules.account.api.routes.workspaces import (
        router as account_workspaces,
    )
    from sparkrise.modules.account.api.routes.workbench import (
        router as account_workbench,
    )

    router.include_router(account_session_context)
    router.include_router(account_workspaces)
    router.include_router(account_workbench)
    router.include_router(account_memberships)
    router.include_router(account_role_capabilities)
    router.include_router(account_quotes)
    router.include_router(account_invitations)
    # 自助注册（与邀请并存的开户路径）：POST /api/v1/account/registrations
    router.include_router(account_registrations)
    router.include_router(account_credentials)

    # plan 业务路由（计划 / 内容项 / 剧本修订 / 确认 / 回退 / 日历批量 / 导出）
    # 覆盖 03 §2 的 PL-01~PL-10
    from sparkrise.modules.plan.api.routes.contents import router as plan_contents
    from sparkrise.modules.plan.api.routes.plans import router as plan_plans
    from sparkrise.modules.plan.api.routes.scripts import router as plan_scripts

    router.include_router(plan_plans)
    router.include_router(plan_contents)
    router.include_router(plan_scripts)

    # production 业务路由（生成任务 / 编辑版本 / 镜头与音频重生成）
    # 覆盖 03 §2 的 PR-01~PR-09
    from sparkrise.modules.production.api.routes.batches import router as production_batches
    from sparkrise.modules.production.api.routes.briefs import router as production_briefs
    from sparkrise.modules.production.api.routes.edits import router as production_edits
    from sparkrise.modules.production.api.routes.studio import router as production_studio
    from sparkrise.modules.production.api.routes.tasks import router as production_tasks

    router.include_router(production_tasks)
    router.include_router(production_edits)
    router.include_router(production_batches)
    router.include_router(production_studio)
    router.include_router(production_briefs)

    # viral 客户路由（爆款素材 / 结构 / 改写 / 确认 / 交接）
    # 覆盖 03 §2 的 VR-01 ~ VR-08，另含 1 个补充软删（未登记进 §2，见模块文档）
    from sparkrise.modules.viral.api.routes.viral import router as viral_routes

    router.include_router(viral_routes)

    # conversation 客户路由（本人私有对话）
    # 覆盖 03 §2.1 的 CH-01 ~ CH-06、CH-08 ~ CH-10；CH-07(SSE) 未实现，见模块文档
    from sparkrise.modules.conversation.api.routes.conversation import (
        router as conversation_routes,
    )

    router.include_router(conversation_routes)

    # run 观测：`03` §11 的 `status_url` / `events_url`。
    # 12 个异步受理共用这一份实现（`GET /api/v1/{owner}/runs/{run_id}` 与 `/events`），
    # 不按 owner 各写一份。
    from sparkrise.app.run_observation import router as run_observation

    router.include_router(run_observation)

    # ai 模块**不注册客户 HTTP 路由**：03 §4 把 invoke_model / query_invocation /
    # cancel_invocation 等定义为「内部命令」，§14 明确「无内部HTTP」走本地 port；
    # §2 line 7 的客户 owner 白名单里也没有 ai。见 modules/ai/api/routes/__init__.py。

    # asset 业务路由（品牌 / 素材库 / 分类 / 素材 / 上传 / 知识 / 头像 /
    # 模型准入 / 产物导出 / 业务层级）
    # 覆盖 03 §2 的 AS-01 ~ AS-39。
    # 其中 brands 与 ai_paths 还挂着原 `/ai/*` 绝对路径（03 §7），
    # 所以它们额外导出一个 ai_router。
    from sparkrise.modules.asset.api.routes import ai_paths as asset_ai_paths
    from sparkrise.modules.asset.api.routes import artifacts as asset_artifacts
    from sparkrise.modules.asset.api.routes import assets as asset_assets
    from sparkrise.modules.asset.api.routes import avatars as asset_avatars
    from sparkrise.modules.asset.api.routes import brands as asset_brands
    from sparkrise.modules.asset.api.routes import categories as asset_categories
    from sparkrise.modules.asset.api.routes import hierarchy as asset_hierarchy
    from sparkrise.modules.asset.api.routes import knowledge as asset_knowledge
    from sparkrise.modules.asset.api.routes import libraries as asset_libraries
    from sparkrise.modules.asset.api.routes import models as asset_models
    from sparkrise.modules.asset.api.routes import uploads as asset_uploads

    for _asset_router in (
        asset_brands.router,
        asset_brands.ai_router,
        asset_libraries.router,
        asset_categories.router,
        asset_assets.router,
        asset_uploads.router,
        asset_knowledge.router,
        asset_avatars.router,
        asset_models.router,
        asset_artifacts.router,
        asset_hierarchy.router,
        asset_ai_paths.router,
    ):
        router.include_router(_asset_router)

    # insight 指标路由（IN-01 ~ IN-04：导入 / 行错误 / 同步 / 观察查询）
    from sparkrise.modules.insight.api.routes.metrics import router as insight_metrics

    router.include_router(insight_metrics)

    # insight 报告 / 建议 / 事件（IN-05 ~ IN-08）
    from sparkrise.modules.insight.api.routes.reports import router as insight_reports

    router.include_router(insight_reports)

    # insight 市场数据（IN-09 / IN-10 / IN-11，CHG-013）
    from sparkrise.modules.insight.api.routes.market import router as insight_market

    router.include_router(insight_market)

    # distribution 平台账号（DS-01 / DS-02 / DS-07）
    from sparkrise.modules.distribution.api.routes.platforms import (
        router as distribution_platforms,
    )

    router.include_router(distribution_platforms)

    # distribution 发布 / 导出 / 文案（DS-03 ~ DS-06、DS-08）
    from sparkrise.modules.distribution.api.routes.publishing import (
        router as distribution_publishing,
    )

    router.include_router(distribution_publishing)

    # ---------- 客户 realm：/api/v1/{owner} ----------
    # S1 起各模块在 modules/{owner}/api/routes 下建 router 并注册到这里。
    # 现在**不注册空 router**，未实现路径落到下面的 404 处理器。
    @router.get("/api/v1/{owner}", include_in_schema=False)
    async def customer_owner_root(owner: str, request: Request) -> dict[str, object]:
        """模块根路径：未实现时明确返回 NOT_IMPLEMENTED，不返回空列表。"""
        if owner not in MODULE_PREFIXES:
            raise NotFoundError(message=f"未知模块 {owner}")
        raise _not_implemented(owner)

    # ---------- console realm：/admin-api/v1/{owner} ----------
    @router.get("/admin-api/v1/{owner}", include_in_schema=False)
    async def console_owner_root(owner: str, request: Request) -> dict[str, object]:
        if owner not in MODULE_PREFIXES:
            raise NotFoundError(message=f"未知模块 {owner}")
        raise _not_implemented(owner)

    return router


def _not_implemented(owner: str) -> Exception:
    """统一的「尚未实现」异常。

    用 503 + E0007 而不是 404：404 会让前端以为路径写错，
    503 明确表示「服务端能力未就绪」，与 `03` §223 语义一致。
    """
    from sparkrise.common.contracts.errors import DependencyUnavailableError

    return DependencyUnavailableError(
        message=f"{owner} 模块尚未启用",
        reason=ReasonCode.NOT_IMPLEMENTED,
    )


def realm_of_path(path: str) -> Realm | None:
    """按路径判断 realm（供中间件与测试使用）。"""
    if path.startswith(("/admin-api/", "/admin/")):
        return Realm.CONSOLE
    if path.startswith(("/api/", "/brandvault/", "/public/")):
        return Realm.CUSTOMER
    return None


def register_realm_router(app: FastAPI) -> None:
    """把主 router 挂到 app。"""
    app.include_router(build_router())


def assert_realm_matches_header(request: Request) -> None:
    """校验 Nginx 注入的 ``X-Realm`` 与路径是否一致。

    `21` §3：Nginx 覆盖代理头，web 再以 route realm / 实际可信 Host/Origin 校验，
    **不信任用户伪造 X-Forwarded/realm/header**。

    因此这里做的是**一致性交叉校验**：路径推出的 realm 必须与头一致，
    不一致直接拒（防止有人手工构造 ``X-Realm: console`` 混入管理端）。
    """
    path = request.url.path
    expected = realm_of_path(path)
    if expected is None:
        return

    header_realm = request.headers.get("x-realm")
    if header_realm is not None and header_realm != expected.value:
        raise ValidationError(
            message="realm 与路径不一致",
            reason=ReasonCode.AUTH_REALM_MISMATCH,
            http_status=403,
        )
