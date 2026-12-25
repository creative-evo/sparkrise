"""剧本修订详情（`PL-07`）。

| ID | 方法/路径 | 实现 |
| --- | --- | --- |
| PL-07 | ``GET /api/v1/plan/script-revisions/{script_revision_id}`` | ✅ |

## 只读，且 GET 不创建版本

`03` 原文「完整脚本/分镜/确认hash只读，不因GET创建版本」。
这是对「懒创建」的明确禁止：版本只能由 `PL-04` POST 产生。
一旦 GET 顺手建版，刷新页面就会把版本号推高、把 ``confirmed_hash`` 冲掉，
用户会莫名看到「需要重新确认」。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict

from sparkrise.common.auth.capabilities import Capability
from sparkrise.common.contracts.errors import NotFoundError
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.common.db import session_scope
from sparkrise.modules.plan.api.routes.shared import (
    as_int,
    content_fingerprint,
    current_scope,
    engine_of,
)
from sparkrise.modules.plan.infrastructure.persistence.repositories import (
    ScriptRevisionRepository,
)

router = APIRouter(prefix="/api/v1/plan", tags=["plan"])


class ScriptRevisionView(BaseModel):
    """`PL-07`：完整脚本/分镜/指纹（白名单）。

    ``input_hash`` 是**生成输入**指纹、``confirmed_hash`` 是**内容**指纹，
    两者都暴露：前端要能显示「这一版由什么输入生成、确认的是哪份内容」。

    ``content_hash`` 是**当前内容**的指纹（``PL-05`` 确认时比对的正是它）。
    """

    model_config = ConfigDict(extra="forbid")

    script_revision_id: str
    content_id: str
    version_no: int
    title: str
    script: str
    storyboard: list[Any] | dict[str, Any] | None
    bgm_suggestion: str | None
    cover_suggestion: str | None
    input_hash: str | None
    #: **内容指纹**（``sha256(json({title, script, storyboard}))`` 的 hex）——
    #: `PL-05` 确认时比对的就是它，前端**必须原样回传**。
    #:
    #: **必须使用本字段，不要在前端复刻 `script_fingerprint`。**
    #:
    #: 它依赖 Python ``json.dumps`` 的浮点表示与键序，**跨语言无法保证逐字节一致**：
    #: ``3.0`` → Python ``"3.0"`` / JS ``"3"``；``1e16`` → ``"1e+16"`` /
    #: ``"10000000000000000"``；``1e-7`` → ``"1e-07"`` / ``"1e-7"``（均已实测分叉）。
    #:
    #: 前端复刻出来的指纹会让**合法内容被 409 拒确认**——这比「多一次传输」
    #: 严重得多。这是契约缺口，不是性能优化点。
    content_hash: str
    source_service: str | None
    source_version_id: str | None
    status: str
    confirmed_by: str | None
    confirmed_at: datetime | None
    revision: RevisionInt
    created_at: datetime
    updated_at: datetime


@router.get(
    "/script-revisions/{script_revision_id}", response_model=ScriptRevisionView
)
async def get_script_revision(
    script_revision_id: str, request: Request
) -> ScriptRevisionView:
    """`PL-07`：读单个修订。**只读，不写任何东西。**"""
    scope = current_scope(request)
    scope.require(Capability.CONTENT_EDIT)

    repo = ScriptRevisionRepository()
    async with session_scope(engine_of(request)) as db:
        row = await repo.get(
            db, tenant_id=scope.tenant_id, script_revision_id=script_revision_id
        )
        await db.commit()
    if row is None:
        raise NotFoundError(message="剧本修订不存在")
    return _revision_view(row)


def _revision_view(row: dict[str, Any]) -> ScriptRevisionView:
    # 指纹由后端算：前端复刻 Python 序列化会因浮点（1.0 vs 1）算错。
    # 走 content_fingerprint：与 PL-04/PL-05 同一入口，同一版本只有一个指纹。
    content_hash = content_fingerprint(
        row["title"], row["script"], row.get("storyboard")
    ).hex()
    return ScriptRevisionView(
        script_revision_id=str(row["script_revision_id"]),
        content_id=str(row["content_id"]),
        version_no=as_int(row["version_no"], 1),
        title=str(row["title"]),
        script=str(row["script"]),
        storyboard=row.get("storyboard"),
        bgm_suggestion=row.get("bgm_suggestion"),
        cover_suggestion=row.get("cover_suggestion"),
        input_hash=row.get("input_hash"),
        content_hash=content_hash,
        source_service=row.get("source_service"),
        source_version_id=row.get("source_version_id"),
        status=str(row["status"]),
        confirmed_by=row.get("confirmed_by"),
        confirmed_at=row.get("confirmed_at"),
        revision=as_int(row["revision"], 1),
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )
