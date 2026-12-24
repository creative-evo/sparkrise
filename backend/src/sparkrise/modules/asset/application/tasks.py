"""asset 队列的业务处理器（``asset.parse`` / ``asset.index``）。

## 两个队列分别做什么

| 队列 | 任务名 | 真正做的事 |
| --- | --- | --- |
| ``asset.parse`` | ``sr.asset.parse.media`` | 推进 ``asset_parse_task`` 阶段，把文本切成 ``asset_chunk`` |
| ``asset.index`` | ``sr.asset.index.batch`` | 激活 ``asset_index_version``（蓝绿切换，先退役旧 active） |

## 解析为什么能"真做"

解析分三段，只有第一段需要外部能力：

```
取文本（ASR）        → 需要外部：CAP_ASSET_TRANSCRIBE
切块 + 落 chunk 表   → 本仓可做（ChunkRepository.bulk_create）
推进 parse_task 状态 → 本仓可做（ParseTaskRepository.advance）
```

所以：

- **payload 带 ``text``**（上游已转写好，如 .md/.csv 素材）→ 三段全做，
  ``status`` 从 ``parsing`` 变 ``ready``。
- **payload 不带 text 且未注册 ASR 端口** → 把任务标 ``failed``
  （``error_code=asr_not_configured``、``retryable=1``）并抛
  :class:`PortNotConfiguredError`。**不写空 chunk、不把状态推到 ready**——
  伪造一个"解析完成但没有内容"的素材比报错危险得多。

## 索引为什么不需要外部能力

``asset_index_version`` 的别名/物理集合分离把"切换"这件事做在库里：
应用只读 ``active_alias``，向量库那边的物理集合名由
``physical_collection`` 承载。所以激活就是一次 CAS 更新 + 退役旧版本，
本仓能完整实现。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.external_ports import (
    CAP_ASSET_TRANSCRIBE,
    PortNotConfiguredError,
    await_result,
    get_port,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.asset.infrastructure.persistence.processing_repository import (
    ChunkRepository,
    IndexVersionRepository,
    ParseTaskRepository,
)

log = get_logger("asset.tasks")

TASK_NAME_PARSE = "sr.asset.parse.media"
TASK_NAME_INDEX = "sr.asset.index.batch"

#: 解析进度节点（stage → progress）
_PROGRESS_CHUNKING = 40
_PROGRESS_DONE = 100


class ParsePayload(BaseModel):
    """``asset.parse`` 载荷。

    ``text`` / ``index_version_id`` / ``embedding_model_version_id``
    都可选：不带 text 就必须有 ASR 端口，不带索引版本就只推进状态不落 chunk。
    """

    model_config = ConfigDict(extra="forbid")

    parse_id: str
    text: str | None = None
    index_version_id: str | None = None
    embedding_model_version_id: str | None = None
    chunk_chars: int = 500


class IndexPayload(BaseModel):
    """``asset.index`` 载荷。``expected_revision`` 缺省时从库里读。"""

    model_config = ConfigDict(extra="forbid")

    index_version_id: str
    expected_revision: int | None = None
    active_alias: str | None = None


def split_text(text_content: str, *, chunk_chars: int = 500) -> list[dict[str, Any]]:
    """把长文本切成带动画/时间戳留空的分块。

    **按段落优先、超长再硬切**：段落边界切出来的块语义完整，
    硬切只用于单段超长（无换行的长句），避免出现"半句话"块。

    ``point_id`` 用 ``pt_0001`` 形式——它在**索引版本内**唯一即可
    （``asset_chunk`` 的唯一键含 ``index_version_id``），不跨版本复用。
    """
    if chunk_chars < 50:
        raise ValidationError(
            message="chunk_chars 必须 >= 50",
            reason=ReasonCode.VALIDATION_FAILED,
        )
    body = (text_content or "").strip()
    if not body:
        return []

    pieces: list[str] = []
    buf = ""
    for para in body.split("\n"):
        para = para.strip()
        if not para:
            continue
        if len(para) > chunk_chars:
            # 先冲掉累积，再把超长段硬切
            if buf:
                pieces.append(buf)
                buf = ""
            for i in range(0, len(para), chunk_chars):
                pieces.append(para[i : i + chunk_chars])
            continue
        if len(buf) + len(para) + 1 <= chunk_chars:
            buf = f"{buf}\n{para}" if buf else para
        else:
            pieces.append(buf)
            buf = para
    if buf:
        pieces.append(buf)

    return [
        {"point_id": f"pt_{idx + 1:04d}", "text": p}
        for idx, p in enumerate(pieces)
        if p.strip()
    ]


async def _sync_to_brandvault(
    session: Any, *, tenant_id: str, asset_version_id: str | None
) -> dict[str, Any] | None:
    """未配置 brandvault 返回 None（零行为变化）；配置了就同步，任何失败只记日志。

    返回值放进本次解析结果的 ``brandvault`` 字段（不写库）。已知缺口：解析成功后不会再同步，
    brandvault 宕机期间入库的版本需要重新解析才能补上；许可撤销 / 素材删除也不会通知 brandvault，
    由出片结算前的 ``verify_render_sources`` 兜底。
    """
    from sparkrise.common.config.settings import get_settings
    from sparkrise.common.providers.brandvault import BrandvaultClient, brandvault_config_problem

    settings = get_settings()
    if brandvault_config_problem(settings) is not None or not asset_version_id:
        return None
    from sparkrise.common.storage import build_object_storage
    from sparkrise.modules.asset.application.brandvault_sync import sync_version

    try:
        return await sync_version(
            session,
            client=BrandvaultClient(settings),
            storage=build_object_storage(settings),
            tenant_id=tenant_id,
            asset_version_id=str(asset_version_id),
            ttl_seconds=int(settings.brandvault_source_url_ttl_seconds),
        )
    except Exception as exc:  # AI 服务故障不能挡住素材入库
        log.warning(
            "素材同步到 brandvault 失败（不影响本解析；需重新解析才会再同步）",
            extra=log_extra(
                event_name="asset.brandvault.sync_failed",
                operation_id=str(asset_version_id),
                error_type=type(exc).__name__,
            ),
        )
        return {"brandvault": f"failed:{type(exc).__name__}"}


async def handle_parse(session: Any, envelope: Any) -> dict[str, Any]:
    """推进一次素材解析（幂等：已是 ready 直接返回）。"""
    payload = ParsePayload.model_validate(envelope.payload)
    repo = ParseTaskRepository()

    task = await repo.get(session, tenant_id=envelope.scope.tenant_id, parse_id=payload.parse_id)
    if task is None:
        raise NotFoundError(message="解析任务不存在")
    if task["status"] == "ready":
        # 重复投递：不改任何行，直接返回（幂等）
        return {"parse_id": payload.parse_id, "status": "ready", "unchanged": True}
    if task["status"] == "failed":
        raise ConflictError(message="解析任务已失败：需先重试（bump_run_version）再执行")

    # 配了 brandvault 就把版本交给它做镜头级解析（尽力而为，失败不影响本解析）
    brandvault = await _sync_to_brandvault(
        session, tenant_id=envelope.scope.tenant_id, asset_version_id=task.get("asset_version_id")
    )

    revision = int(task["revision"])
    run_version = int(task["last_run_version"])

    text_content = payload.text
    degrade: dict[str, Any] = {}
    if text_content is None:
        port = get_port(CAP_ASSET_TRANSCRIBE)
        if port is None:
            # 先记失败（可重试），再抛——库里有据可查，不吞
            await repo.fail(
                session,
                tenant_id=envelope.scope.tenant_id,
                parse_id=payload.parse_id,
                expected_revision=revision,
                expected_run_version=run_version,
                error_code="asr_not_configured",
                retryable=True,
                degrade={"transcribing": "asr_not_configured"},
            )
            raise PortNotConfiguredError(CAP_ASSET_TRANSCRIBE, task_name=TASK_NAME_PARSE)

        port_result = await await_result(
            port(
                asset_id=task["asset_id"],
                asset_version_id=task["asset_version_id"],
                payload=envelope.payload,
            )
        )
        if isinstance(port_result, dict):
            text_content = port_result.get("text")
            degrade = dict(port_result.get("degrade") or {})
        else:
            text_content = port_result
        if not text_content or not str(text_content).strip():
            await repo.fail(
                session,
                tenant_id=envelope.scope.tenant_id,
                parse_id=payload.parse_id,
                expected_revision=revision,
                expected_run_version=run_version,
                error_code="transcript_empty",
                retryable=False,
                degrade={**degrade, "transcribing": "empty"},
            )
            raise ValidationError(
                message="转写结果为空：无法分块（已标记不可重试）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

    # ---- 阶段 1：进入 chunking ----
    await repo.advance(
        session,
        tenant_id=envelope.scope.tenant_id,
        parse_id=payload.parse_id,
        expected_revision=revision,
        expected_run_version=run_version,
        stage="chunking",
        progress=_PROGRESS_CHUNKING,
        status="parsing",
    )
    revision += 1

    chunks = split_text(str(text_content), chunk_chars=payload.chunk_chars)

    # ---- 阶段 2：落 chunk（需要索引版本；没有就只推进状态）----
    written = 0
    if payload.index_version_id and payload.embedding_model_version_id and chunks:
        written = await ChunkRepository().bulk_create(
            session,
            tenant_id=envelope.scope.tenant_id,
            workspace_id=task["workspace_id"],
            library_id=task["library_id"],
            business_node_id=task["business_node_id"],
            index_version_id=payload.index_version_id,
            embedding_model_version_id=payload.embedding_model_version_id,
            source_type="asset",
            chunks=chunks,
            asset_uid=task["asset_id"],
            asset_version_id=task["asset_version_id"],
        )

    # ---- 阶段 3：完成 ----
    await repo.advance(
        session,
        tenant_id=envelope.scope.tenant_id,
        parse_id=payload.parse_id,
        expected_revision=revision,
        expected_run_version=run_version,
        stage="done",
        progress=_PROGRESS_DONE,
        status="ready",
        index_status="ready" if written else "pending",
    )

    log.info(
        "素材解析完成",
        extra=log_extra(
            event_name="asset.parse.done",
            operation_id=payload.parse_id,
            safe_reason=f"chunks={written}",
        ),
    )
    out: dict[str, Any] = {
        "parse_id": payload.parse_id,
        "status": "ready",
        "chunks": written,
        "stage": "done",
    }
    if brandvault is not None:
        out["brandvault"] = brandvault
    return out


async def handle_index(session: Any, envelope: Any) -> dict[str, Any]:
    """激活索引版本（蓝绿切换）。

    真实动作在 ``IndexVersionRepository.activate``：先退役同作用域旧
    active（避免撞唯一键），再置目标为 active 并写 ``active_alias``。
    """
    payload = IndexPayload.model_validate(envelope.payload)

    expected_revision = payload.expected_revision
    if expected_revision is None:
        # 没有 getter：直接读 revision（本模块自己的表）
        row = (
            await session.execute(
                text(
                    "SELECT revision FROM asset_index_version"
                    " WHERE tenant_id = :t AND index_version_id = :ivid"
                    " LIMIT 1"
                ),
                {"t": envelope.scope.tenant_id, "ivid": payload.index_version_id},
            )
        ).mappings().first()
        if row is None:
            raise NotFoundError(message="索引版本不存在")
        expected_revision = int(row["revision"])

    await IndexVersionRepository().activate(
        session,
        tenant_id=envelope.scope.tenant_id,
        index_version_id=payload.index_version_id,
        expected_revision=expected_revision,
        active_alias=payload.active_alias,
    )
    return {"index_version_id": payload.index_version_id, "status": "active"}


async def handle(session: Any, envelope: Any) -> dict[str, Any]:
    """默认入口（等价 ``handle_parse``）。

    装配时按队列显式指到 ``handle_parse`` / ``handle_index``；
    保留本函数只为「一个模块一个入口」的可读性。
    """
    return await handle_parse(session, envelope)


__all__ = [
    "TASK_NAME_PARSE",
    "TASK_NAME_INDEX",
    "ParsePayload",
    "IndexPayload",
    "split_text",
    "handle_parse",
    "handle_index",
    "handle",
]
