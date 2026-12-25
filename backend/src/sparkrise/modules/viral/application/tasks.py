"""viral 队列的业务处理器（``viral.viral``）。

## 双版本守卫是这一队的核心

``mark_structured`` 同时校验两个版本：

| 守卫 | 防什么 |
| --- | --- |
| ``revision`` | 行被并发改过 |
| ``source_revision`` | **原素材被替换/编辑过**，旧的结构拆解已失效 |

第二个容易被忽略：用户在结构拆解跑的过程中换了素材，跑完的结果属于旧素材。
只校验 ``revision`` 会发现不了——因为 ``revision`` 在素材字段更新时也变了，
但""谁变了"说不清。两个一起校验才能给出准确的冲突原因。

## 结构拆解本身要外部能力

``viral.analyze``（LLM 拆钩子/节奏/结构 + 抓取原视频）本仓没有实现。
payload 带 ``result`` 就直接落库；否则调端口，未注册即
:class:`PortNotConfiguredError`，状态保持 ``imported`` 不动。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from sparkrise.common.contracts.errors import ConflictError, NotFoundError
from sparkrise.common.external_ports import (
    CAP_VIRAL_ANALYZE,
    PortNotConfiguredError,
    await_result,
    get_port,
)
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.viral.infrastructure.persistence.repositories import ViralRepository

log = get_logger("viral.tasks")

TASK_NAME_VIRAL = "sr.viral.viral.batch"

#: 已完成结构拆解（重复投递直接返回）
_DONE = frozenset({"structured", "confirmed", "adapting"})


class ViralResult(BaseModel):
    """结构拆解结果。``structure`` 不能为空（空结构等于没拆）。"""

    model_config = ConfigDict(extra="forbid")

    structure: dict[str, Any] = Field(min_length=1)
    hooks: list[dict[str, Any]] = Field(default_factory=list)
    degrades: list[dict[str, Any]] | None = None


class ViralPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    viral_id: str
    result: ViralResult | None = None
    #: 可直接拆解的字幕/文案文本（`viral_analyze` 执行器从素材读出的输入）。
    #: 链接/文件没有本地文本时留空：由端口显式失败，绝不编造结构。
    text: str | None = None


async def handle_viral(session: Any, envelope: Any) -> dict[str, Any]:
    """写入爆款结构拆解结果（双版本守卫）。"""
    tenant_id = envelope.scope.tenant_id
    payload = ViralPayload.model_validate(envelope.payload)

    repo = ViralRepository()
    viral = await repo.get(session, tenant_id=tenant_id, viral_id=payload.viral_id)
    if viral is None:
        raise NotFoundError(message="爆款素材不存在")
    if str(viral["status"]) in _DONE:
        return {"viral_id": payload.viral_id, "status": str(viral["status"]), "unchanged": True}
    if str(viral["status"]) not in {"imported", "structuring"}:
        raise ConflictError(message=f"素材状态 {viral['status']} 不允许写入结构结果")

    result = payload.result
    if result is None:
        port = get_port(CAP_VIRAL_ANALYZE)
        if port is None:
            raise PortNotConfiguredError(CAP_VIRAL_ANALYZE, task_name=TASK_NAME_VIRAL)
        produced = await await_result(
            port(
                viral_id=payload.viral_id,
                tenant_id=tenant_id,
                source_url=viral.get("source_url"),
                source_key=viral.get("source_key"),
                payload=envelope.payload,
            )
        )
        result = ViralResult.model_validate(produced)

    await repo.mark_structured(
        session,
        tenant_id=tenant_id,
        viral_id=payload.viral_id,
        expected_revision=int(viral["revision"]),
        expected_source_revision=int(viral["source_revision"]),
        structure=result.structure,
        hooks=result.hooks,
        degrades=result.degrades,
    )

    log.info(
        "爆款结构拆解完成",
        extra=log_extra(event_name="viral.structured", operation_id=payload.viral_id),
    )
    return {
        "viral_id": payload.viral_id,
        "status": "structured",
        "hooks": len(result.hooks),
    }


__all__ = ["TASK_NAME_VIRAL", "ViralPayload", "ViralResult", "handle_viral"]
