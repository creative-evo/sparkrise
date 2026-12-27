"""production 模块仓储（生成任务 / 编辑版本 / 单镜头重生成）。

依据（真实 DDL 反查，2026-12-11）：

| 表 | 唯一键 | 语义 |
| --- | --- | --- |
| ``production_generate_task`` | ``(tenant, task_id)`` | **无 idempotency_key 唯一键**！ |
| ``production_edit_version`` | ``(tenant, task_id, version_no)`` | 自引用链 ``parent_edit_id`` |
| ``production_regen_shot`` | ``(tenant, regen_id)`` | 基于 ``parent_edit_revision`` |

## 三个核心设计

### 1. ``generate_task`` 的点数三段式

| 字段 | 作用 |
| --- | --- |
| ``points_reservation_id`` | 预扣凭据（任务启动时冻结点数） |
| ``cost_points`` | 实际消耗 |
| ``billing_command_id`` | 结算命令（幂等） |

**为什么需要三段**：AI 生成是**长任务且可能失败**。

- 启动时**预扣**（防止余额被并发任务花光）
- 成功后**结算**（按实际消耗扣）
- 失败后**释放**（退回预扣）

若只做「成功时扣」，并发场景下用户余额可能变负。
若只做「启动时扣」，失败后钱不退。

### 2. **``idempotency_key`` 无唯一键**（重要发现）

DDL 里 `idempotency_key VARCHAR(1024) NOT NULL`，
但**没有任何唯一索引包含它**。

而 `uk_generate_task` 只有 `(tenant, task_id)` 与 `(tenant, library_id, task_id)`。

**含义**：数据库层**不保证**幂等键唯一。可能的解释：

| 可能 | 判断 |
| --- | --- |
| 故意留给应用层（幂等键可能很长，超索引长度限制） | **最可能**（1024 字符 × utf8mb4 = 4096 字节，超 InnoDB 索引上限 3072） |
| DDL 遗漏 | 可能，但已冻结不宜改 |

**所以应用层必须自己查重**。我在 `create()` 里加了预检，
并明确注释这个限制——**不能让调用方误以为数据库会拦**。

### 3. ``edit_version`` 的草稿链

| 字段 | 作用 |
| --- | --- |
| ``parent_edit_id`` | 基于哪个编辑版本（自引用） |
| ``is_draft`` | 是否草稿 |
| ``version_no`` | 在同一 task 内递增 |

**草稿的意义**：用户反复调整时间轴时，不该每次都产生正式版本。
`is_draft=1` 的版本可以被后续草稿替换，只有确认后才 `is_draft=0`。

### 4. ``regen_shot`` 绑定 ``parent_edit_revision``

单镜头重生成必须记录「基于编辑的哪个修订」。
否则重生成结果应用到编辑时，无法判断编辑是否已被改过（乐观并发）。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.db_cas import CasSpec, cas_update, stale_guard
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("production.repo")

#: 生成任务状态
TASK_STATUS: frozenset[str] = frozenset(
    {"generating", "ready", "failed", "cancelled", "expired"}
)

#: 编稿状态
EDIT_STATUS: frozenset[str] = frozenset(
    {"editing", "rendering", "ready", "failed"}
)

#: 重生成状态
REGEN_STATUS: frozenset[str] = frozenset(
    {"running", "ready", "failed"}
)

#: 审核状态
AUDIT_STATUS: frozenset[str] = frozenset(
    {"pending", "approved", "rejected", "skipped"}
)

#: 生成模式
GENERATE_MODES: frozenset[str] = frozenset(
    {"script_to_video", "image_to_video", "avatar_talk", "mixed"}
)

#: 素材偏好
MATERIAL_PREFERENCES: frozenset[str] = frozenset(
    {"real_first", "ai_first", "real_only", "ai_only"}
)

#: 常见的宽高比（不强校验，仅白名单基础集合）
RATIOS: frozenset[str] = frozenset(
    {"9:16", "16:9", "1:1", "4:3", "3:4", "21:9"}
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _json_out(raw: Any) -> Any:
    if raw is None:
        return None
    if isinstance(raw, (dict, list, int, float, bool)):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except Exception:  # noqa: BLE001
            return None
    return None


def _j(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def input_fingerprint(payload: dict) -> bytes:
    """生成输入指纹（``BINARY(32)``）。**sort_keys 保证键序无关**。"""
    return hashlib.sha256(_j(payload).encode("utf-8")).digest()


def timeline_fingerprint(tracks: list, style_params: dict, subtitles: list) -> bytes:
    """时间轴指纹（``BINARY(32)``）。

    **包含 tracks / style_params / subtitles 三者**：
    任一项变化都意味着渲染结果不同，必须重渲染。
    只算 tracks 的话，改字幕不会触发重渲染——用户会看到旧字幕。
    """
    payload = _j(
        {
            "tracks": tracks,
            "style_params": style_params,
            "subtitles": subtitles,
        }
    )
    return hashlib.sha256(payload.encode("utf-8")).digest()


class GenerateTaskRepository:
    """生成任务。**点数三段式 + 应用层幂等**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        content_id: str,
        mode: str,
        workflow_run_id: str,
        idempotency_key: str,
        ratio: str = "9:16",
        voice: str | None = None,
        bgm: str | None = None,
        target_duration: int = 30,
        material_preference: str = "real_first",
        avatar_id: str | None = None,
        knowledge_ids: list[str] | None = None,
        asset_refs: list[dict] | None = None,
        model_version_id: str | None = None,
        script_revision_ref: str | None = None,
        script_snapshot: dict | None = None,
        source_snapshot: dict | None = None,
        pricing_policy_id: str | None = None,
        prompt_version_id: str | None = None,
        workflow_version_id: str | None = None,
    ) -> dict:
        """建生成任务。

        ## **幂等靠应用层预检**

        DDL 里 ``idempotency_key`` 没有唯一索引（1024 字符超索引上限），
        所以这里用 ``SELECT`` 预检。**注意这是弱保证**——
        并发同时提交同一 key 时仍可能双插。

        如果需要强保证，应在 **Redis** 加分布式锁（work 实例），
        或用 ``INSERT ... SELECT WHERE NOT EXISTS`` 单语句原子插入。
        本实现用后者（原子性由数据库保证）。
        """
        if mode not in GENERATE_MODES:
            raise ValidationError(
                message=f"非法 mode {mode}；允许 {sorted(GENERATE_MODES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if material_preference not in MATERIAL_PREFERENCES:
            raise ValidationError(
                message=f"非法 material_preference {material_preference}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if ratio not in RATIOS:
            raise ValidationError(
                message=f"不支持的 ratio {ratio}；允许 {sorted(RATIOS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if target_duration <= 0:
            raise ValidationError(
                message="target_duration 必须 > 0",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not idempotency_key.strip() or len(idempotency_key) > 1024:
            raise ValidationError(
                message="idempotency_key 非法（1-1024 字符）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        tid = _new_id("ptk")
        now = datetime.now(UTC)
        fp = input_fingerprint(
            {
                "content_id": content_id,
                "mode": mode,
                "ratio": ratio,
                "script_revision_ref": script_revision_ref,
                "source_snapshot": source_snapshot or {},
            }
        )

        # 原子插入：WHERE NOT EXISTS 保证同 key 不会双插
        result = await session.execute(
            text(
                """
                INSERT INTO production_generate_task (
                    tenant_id, workspace_id, task_id, library_id, content_id,
                    mode, ratio, voice, bgm, target_duration, material_preference,
                    avatar_id, knowledge_ids, asset_refs, status, progress,
                    cost_points, output_key, cover_key, ai_label, audit_status,
                    error_code, retry_count, idempotency_key,
                    created_at, finished_at, updated_at, revision,
                    model_version_id, model_snapshot, workflow_run_id,
                    last_run_version, script_revision_ref, script_snapshot,
                    input_hash, source_snapshot, points_reservation_id,
                    billing_command_id, pricing_policy_id, prompt_version_id,
                    workflow_version_id, approval_ref, artifact_id,
                    business_node_id
                )
                SELECT
                    :t, :w, :tid, :lib, :cid,
                    :mode, :ratio, :voice, :bgm, :dur, :pref,
                    :avid, CAST(:kids AS JSON), CAST(:refs AS JSON),
                    'generating', 0,
                    0, NULL, NULL, 0, 'pending',
                    NULL, 0, :ikey,
                    :now, NULL, :now, 1,
                    :mvid, CAST('{}' AS JSON), :wrid,
                    1, :sref, CAST(:ssnap AS JSON),
                    :ihash, CAST(:src AS JSON), NULL,
                    NULL, :ppid, :pvid,
                    :wvid, NULL, NULL,
                    :node
                 FROM DUAL
                 WHERE NOT EXISTS (
                     SELECT 1 FROM production_generate_task
                      WHERE tenant_id = :t AND idempotency_key = :ikey
                 )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "tid": tid,
                "lib": library_id,
                "cid": content_id,
                "mode": mode,
                "ratio": ratio,
                "voice": voice,
                "bgm": bgm,
                "dur": target_duration,
                "pref": material_preference,
                "avid": avatar_id,
                "kids": _j(knowledge_ids or []),
                "refs": _j(asset_refs or []),
                "ikey": idempotency_key,
                "now": to_db_naive(now),
                "mvid": model_version_id,
                "wrid": workflow_run_id,
                "sref": script_revision_ref,
                "ssnap": _j(script_snapshot or {}),
                "ihash": fp,
                "src": _j(source_snapshot or {}),
                "ppid": pricing_policy_id,
                "pvid": prompt_version_id,
                "wvid": workflow_version_id,
                "node": business_node_id,
            },
        )

        if (result.rowcount or 0) == 0:
            # 幂等命中：返回已有的
            existing = (
                await session.execute(
                    text(
                        """
                        SELECT task_id, status, revision FROM production_generate_task
                         WHERE tenant_id = :t AND idempotency_key = :ikey
                         LIMIT 1
                        """
                    ),
                    {"t": tenant_id, "ikey": idempotency_key},
                )
            ).mappings().first()
            if existing:
                log.info(
                    "生成任务幂等命中",
                    extra=log_extra(event_name="production.task.idempotent"),
                )
                return {
                    "task_id": existing["task_id"],
                    "idempotent": True,
                    "status": existing["status"],
                    "revision": int(existing["revision"]),
                }
            raise ConflictError(message="幂等键冲突但查不到记录，请重试")

        return {"task_id": tid, "idempotent": False, "status": "generating", "revision": 1}

    async def reserve_points(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        task_id: str,
        expected_revision: int,
        reservation_id: str,
        reserved_points: int,
    ) -> None:
        """记录点数**预扣**凭据（任务启动时）。

        ``cost_points`` 此时记的是**预扣上限**（不是实际消耗）。
        结算时会被改成实际值。
        """
        if reserved_points < 0:
            raise ValidationError(
                message="reserved_points 不能为负",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        spec = CasSpec(
            table="production_generate_task",
            scope={"tenant_id": tenant_id, "task_id": task_id},
            assignments={
                "points_reservation_id": reservation_id,
                "cost_points": reserved_points,
            },
        )
        await cas_update(session, spec, expected_revision=expected_revision)

    async def settle(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        task_id: str,
        expected_revision: int,
        expected_run_version: int,
        actual_points: int,
        billing_command_id: str,
        artifact_id: str | None = None,
        output_key: str | None = None,
        cover_key: str | None = None,
        ai_label: bool = False,
    ) -> None:
        """**结算**：任务成功，按实际消耗扣点。

        - ``cost_points`` 改为**实际值**（不是预扣上限）
        - ``billing_command_id`` 记录结算命令（幂等）
        - ``status=ready``、``finished_at`` 写入

        用 ``cas_update_with_run_version`` 的模式防陈旧 worker 回写。
        """
        if actual_points < 0:
            raise ValidationError(
                message="actual_points 不能为负",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        assignments: dict[str, Any] = {
            "status": "ready",
            "cost_points": actual_points,
            "billing_command_id": billing_command_id,
            "ai_label": 1 if ai_label else 0,
        }
        if artifact_id is not None:
            assignments["artifact_id"] = artifact_id
        if output_key is not None:
            assignments["output_key"] = output_key
        if cover_key is not None:
            assignments["cover_key"] = cover_key

        spec = CasSpec(
            table="production_generate_task",
            scope={"tenant_id": tenant_id, "task_id": task_id},
            assignments=assignments,
            extra_where=[stale_guard(), "status = 'generating'"],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        # 追加 finished_at
        sql = sql.replace("updated_at = :__now", "finished_at = :__now, updated_at = :__now")
        params["__rv"] = expected_run_version
        params["__now"] = to_db_naive(datetime.now(UTC))
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="任务状态不允许结算或本次运行已过期"
            )

        log.info(
            "生成任务已结算",
            extra=log_extra(event_name="production.task.settled"),
        )

    async def fail(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        task_id: str,
        expected_revision: int,
        expected_run_version: int,
        error_code: str,
        release_points: bool = True,
    ) -> None:
        """任务失败。

        ``release_points=True`` 时把 ``cost_points`` 清零并清除预扣凭据
        （表示点数已退回）。

        **不清 ``billing_command_id``**：若已结算过再失败，
        需要保留结算凭据供对账（不应静默丢失）。
        """
        spec = CasSpec(
            table="production_generate_task",
            scope={"tenant_id": tenant_id, "task_id": task_id},
            assignments={
                "status": "failed",
                "error_code": error_code,
            },
            extra_where=[stale_guard(), "status = 'generating'"],
        )
        if release_points:
            spec.assignments["cost_points"] = 0
            spec.assignments["points_reservation_id"] = None
        sql, params = spec.build(expected_revision=expected_revision)
        sql = sql.replace(
            "updated_at = :__now",
            "retry_count = retry_count + 1, finished_at = :__now, updated_at = :__now",
        )
        params["__rv"] = expected_run_version
        params["__now"] = to_db_naive(datetime.now(UTC))
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="任务状态不允许标记失败或本次运行已过期")

    async def advance_progress(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        task_id: str,
        expected_revision: int,
        expected_run_version: int,
        progress: int,
    ) -> None:
        """推进进度（0-100）。"""
        if not (0 <= progress <= 100):
            raise ValidationError(
                message="progress 必须在 0-100", reason=ReasonCode.VALIDATION_FAILED
            )
        spec = CasSpec(
            table="production_generate_task",
            scope={"tenant_id": tenant_id, "task_id": task_id},
            assignments={"progress": progress},
            extra_where=[stale_guard()],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        params["__rv"] = expected_run_version
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="任务已被修改或本次运行已过期")

    async def bump_run_version(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        task_id: str,
        expected_revision: int,
    ) -> int:
        """重试：递增 ``last_run_version``，重置状态。

        与 asset/plan 同构——递增后旧 worker 的回写全部失效。
        """
        spec = CasSpec(
            table="production_generate_task",
            scope={"tenant_id": tenant_id, "task_id": task_id},
            assignments={
                "status": "generating",
                "progress": 0,
                "error_code": None,
            },
            extra_where=["status IN ('failed', 'generating')"],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        sql = sql.replace(
            "revision = revision + 1",
            "revision = revision + 1, last_run_version = last_run_version + 1",
        )
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="任务状态不可重试或已被修改")

        cur = (
            await session.execute(
                text(
                    "SELECT last_run_version FROM production_generate_task "
                    "WHERE tenant_id = :t AND task_id = :tid"
                ),
                {"t": tenant_id, "tid": task_id},
            )
        ).scalar_one()
        return int(cur)

    async def get(
        self, session: AsyncSession, *, tenant_id: str, task_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, task_id, library_id, content_id,
                           mode, ratio, voice, bgm, target_duration, material_preference,
                           avatar_id, knowledge_ids, asset_refs, status, progress,
                           cost_points, output_key, cover_key, ai_label, audit_status,
                           error_code, retry_count, idempotency_key,
                           created_at, finished_at, updated_at, revision,
                           model_version_id, model_snapshot, workflow_run_id,
                           last_run_version, script_revision_ref, script_snapshot,
                           input_hash, source_snapshot, points_reservation_id,
                           billing_command_id, pricing_policy_id, prompt_version_id,
                           workflow_version_id, approval_ref, artifact_id,
                           business_node_id
                      FROM production_generate_task
                     WHERE tenant_id = :t AND task_id = :tid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "tid": task_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in (
            "knowledge_ids", "asset_refs", "model_snapshot", "script_snapshot",
            "source_snapshot",
        ):
            d[k] = _json_out(d[k])
        d["input_hash"] = bytes(d["input_hash"]).hex() if d["input_hash"] else None
        for k in ("created_at", "finished_at", "updated_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def get_by_run_id(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> dict | None:
        """按 ``workflow_run_id`` 取任务（run 派发 → 业务任务的一次解析）。

        ``workflow_run_id`` 在 ``PR-01`` 建任务时写入且 1:1（同一事务里一个 run
        只建一个任务），所以这条查询是确定解析而不是猜。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, task_id, library_id, content_id,
                           mode, status, progress, revision,
                           model_version_id, workflow_run_id, last_run_version,
                           input_hash, source_snapshot, points_reservation_id,
                           business_node_id
                      FROM production_generate_task
                     WHERE tenant_id = :t AND workflow_run_id = :rid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "rid": run_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["source_snapshot"] = _json_out(d.get("source_snapshot"))
        d["input_hash"] = bytes(d["input_hash"]).hex() if d["input_hash"] else None
        return d


class EditVersionRepository:
    """编辑版本。**草稿链 + 时间轴指纹**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        task_id: str,
        edited_script: str | None = None,
        replaced_clips: list | None = None,
        subtitles: list | None = None,
        voice: str | None = None,
        bgm: str | None = None,
        tracks: list | None = None,
        style_params: dict | None = None,
        is_draft: bool = True,
        parent_edit_id: str | None = None,
        timeline_schema_version: str = "v1",
        source_snapshot: dict | None = None,
        render_run_id: str | None = None,
    ) -> dict:
        """建编辑版本。``version_no`` 在同一 task 内递增。

        ``timeline_hash`` 由 tracks/style_params/subtitles 三者计算——
        任一项变都意味着需要重渲染。
        """
        tr = tracks or []
        sp = style_params or {}
        sub = subtitles or []

        cur = (
            await session.execute(
                text(
                    """
                    SELECT COALESCE(MAX(version_no), 0)
                      FROM production_edit_version
                     WHERE tenant_id = :t AND task_id = :tid
                    """
                ),
                {"t": tenant_id, "tid": task_id},
            )
        ).scalar_one()

        eid = _new_id("edt")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO production_edit_version (
                    tenant_id, workspace_id, edit_id, library_id, task_id,
                    version_no, edited_script, replaced_clips, subtitles,
                    voice, bgm, tracks, style_params, status, is_draft,
                    output_key, created_at, updated_at, revision, parent_edit_id,
                    timeline_schema_version, timeline_hash, source_snapshot,
                    render_run_id, last_run_version, artifact_id, business_node_id
                ) VALUES (
                    :t, :w, :eid, :lib, :tid,
                    :vno, :script, CAST(:clips AS JSON), CAST(:subs AS JSON),
                    :voice, :bgm, CAST(:tracks AS JSON), CAST(:style AS JSON),
                    'editing', :draft,
                    NULL, :now, :now, 1, :pid,
                    :schema_ver, :thash, CAST(:src AS JSON),
                    :rrid, 1, NULL, :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "eid": eid,
                "lib": library_id,
                "tid": task_id,
                "vno": int(cur) + 1,
                "script": edited_script,
                "clips": _j(replaced_clips or []),
                "subs": _j(sub),
                "voice": voice,
                "bgm": bgm,
                "tracks": _j(tr),
                "style": _j(sp),
                "draft": 1 if is_draft else 0,
                "now": to_db_naive(now),
                "pid": parent_edit_id,
                "schema_ver": timeline_schema_version,
                "thash": timeline_fingerprint(tr, sp, sub),
                "src": _j(source_snapshot or {}),
                "rrid": render_run_id,
                "node": business_node_id,
            },
        )
        return {"edit_id": eid, "version_no": int(cur) + 1, "is_draft": is_draft}

    async def update_timeline(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        edit_id: str,
        expected_revision: int,
        tracks: list | None = None,
        style_params: dict | None = None,
        subtitles: list | None = None,
    ) -> dict:
        """更新时间轴。**重算 ``timeline_hash``**。

        若 hash 未变（用户点了但没真改），仍会 ``revision + 1``——
        因为这是「一次编辑操作」，语义上应留下痕迹。
        """
        cur = (
            await session.execute(
                text(
                    """
                    SELECT tracks, style_params, subtitles
                      FROM production_edit_version
                     WHERE tenant_id = :t AND edit_id = :eid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "eid": edit_id},
            )
        ).mappings().first()
        if cur is None:
            raise NotFoundError(message="编辑版本不存在")

        new_tr = tracks if tracks is not None else (_json_out(cur["tracks"]) or [])
        new_sp = (
            style_params if style_params is not None
            else (_json_out(cur["style_params"]) or {})
        )
        new_sub = (
            subtitles if subtitles is not None
            else (_json_out(cur["subtitles"]) or [])
        )

        spec = CasSpec(
            table="production_edit_version",
            scope={"tenant_id": tenant_id, "edit_id": edit_id},
            assignments={
                "tracks": _j(new_tr),
                "style_params": _j(new_sp),
                "subtitles": _j(new_sub),
                "timeline_hash": timeline_fingerprint(new_tr, new_sp, new_sub),
            },
            extra_where=["status = 'editing'"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="编辑版本已被修改或不是 editing 状态",
        )
        return {"timeline_hash": timeline_fingerprint(new_tr, new_sp, new_sub).hex()}

    async def mark_ready(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        edit_id: str,
        expected_revision: int,
        expected_run_version: int,
        output_key: str,
        artifact_id: str | None = None,
    ) -> None:
        """渲染完成 → ``status=ready``、``is_draft=0``。"""
        spec = CasSpec(
            table="production_edit_version",
            scope={"tenant_id": tenant_id, "edit_id": edit_id},
            assignments={
                "status": "ready",
                "is_draft": 0,
                "output_key": output_key,
            },
            extra_where=[stale_guard(), "status IN ('editing', 'rendering')"],
        )
        if artifact_id is not None:
            spec.assignments["artifact_id"] = artifact_id
        sql, params = spec.build(expected_revision=expected_revision)
        params["__rv"] = expected_run_version
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="编辑版本状态不允许完成或本次运行已过期")

    async def get_brandvault_edit_id(
        self, session: AsyncSession, *, tenant_id: str, render_run_id: str
    ) -> str | None:
        """按 ``render_run_id``（= workflow_run_id）取已持久化的 BV 外部编辑 ID。

        重投时据此只查单、不重复 ``submit_edit``（66 §28 / GAP-05）。
        """
        row = (
            await session.execute(
                text(
                    "SELECT brandvault_edit_id FROM production_edit_version"
                    " WHERE tenant_id = :t AND render_run_id = :rid LIMIT 1"
                ),
                {"t": tenant_id, "rid": render_run_id},
            )
        ).mappings().first()
        if row is None or not row.get("brandvault_edit_id"):
            return None
        return str(row["brandvault_edit_id"])

    async def set_brandvault_edit_id(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        render_run_id: str,
        brandvault_edit_id: str,
    ) -> None:
        """持久化 BV 外部编辑 ID（``submit_edit`` 成功后立即写，重投据此只查单）。"""
        await session.execute(
            text(
                "UPDATE production_edit_version SET brandvault_edit_id = :bveid,"
                " updated_at = :now, revision = revision + 1"
                " WHERE tenant_id = :t AND render_run_id = :rid"
            ),
            {
                "bveid": brandvault_edit_id,
                "t": tenant_id,
                "rid": render_run_id,
                "now": to_db_naive(datetime.now(UTC)),
            },
        )

    async def list_for_task(
        self, session: AsyncSession, *, tenant_id: str, task_id: str
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT edit_id, version_no, status, is_draft, output_key,
                           parent_edit_id, timeline_hash, created_at
                      FROM production_edit_version
                     WHERE tenant_id = :t AND task_id = :tid
                     ORDER BY version_no DESC
                    """
                ),
                {"t": tenant_id, "tid": task_id},
            )
        ).mappings().all()
        return [
            {
                **dict(r),
                "timeline_hash": bytes(r["timeline_hash"]).hex() if r["timeline_hash"] else None,
                "created_at": ensure_utc(r["created_at"]),
            }
            for r in rows
        ]


class RegenShotRepository:
    """单镜头重生成。**绑定父编辑修订**。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        edit_id: str,
        shot_id: str,
        parent_edit_revision: int,
        workflow_run_id: str,
        regen_prompt: str | None = None,
        model_version_id: str | None = None,
    ) -> dict:
        """发起重生成。

        ``parent_edit_revision`` 记录「基于编辑的哪个修订」——
        结果回来时若编辑已被改过，需提醒用户或拒绝应用。
        """
        if not shot_id.strip():
            raise ValidationError(
                message="shot_id 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if parent_edit_revision < 1:
            raise ValidationError(
                message="parent_edit_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        rid = _new_id("rgn")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO production_regen_shot (
                    tenant_id, workspace_id, library_id, regen_id, edit_id,
                    shot_id, regen_prompt, status, error_code,
                    created_at, updated_at, revision,
                    model_version_id, model_snapshot, workflow_run_id,
                    parent_edit_revision, input_hash, result_object_id,
                    result_revision, result_snapshot, business_node_id
                ) VALUES (
                    :t, :w, :lib, :rid, :eid,
                    :sid, :prompt, 'running', NULL,
                    :now, :now, 1,
                    :mvid, CAST('{}' AS JSON), :wrid,
                    :prev, :ihash, NULL,
                    NULL, CAST('{}' AS JSON), :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "rid": rid,
                "eid": edit_id,
                "sid": shot_id,
                "prompt": regen_prompt,
                "now": to_db_naive(now),
                "mvid": model_version_id,
                "wrid": workflow_run_id,
                "prev": parent_edit_revision,
                "ihash": input_fingerprint(
                    {"shot_id": shot_id, "regen_prompt": regen_prompt or ""}
                ),
                "node": business_node_id,
            },
        )
        return {"regen_id": rid, "status": "running"}

    async def complete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        regen_id: str,
        expected_revision: int,
        result_object_id: str,
        result_snapshot: dict | None = None,
    ) -> None:
        """重生成完成，记录结果对象。"""
        spec = CasSpec(
            table="production_regen_shot",
            scope={"tenant_id": tenant_id, "regen_id": regen_id},
            assignments={
                "status": "ready",
                "result_object_id": result_object_id,
                "result_snapshot": _j(result_snapshot or {}),
            },
            extra_where=["status = 'running'"],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        sql = sql.replace(
            "revision = revision + 1",
            "revision = revision + 1, result_revision = revision + 1",
        )
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="重生成任务状态不允许完成")

    async def list_for_edit(
        self, session: AsyncSession, *, tenant_id: str, edit_id: str
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT regen_id, shot_id, status, error_code,
                           parent_edit_revision, result_object_id, created_at
                      FROM production_regen_shot
                     WHERE tenant_id = :t AND edit_id = :eid
                     ORDER BY created_at DESC
                    """
                ),
                {"t": tenant_id, "eid": edit_id},
            )
        ).mappings().all()
        return [
            {**dict(r), "created_at": ensure_utc(r["created_at"])} for r in rows
        ]


class WorkflowStepRepository:
    """已提交的工作流步骤（``production_workflow_step``）。

    ## 为什么分镜落在这里（UE-port-25）

    生成阶段的产物是**分镜**，但 DDL 里没有 ``production_shot`` 表：

    | 候选 | 能用吗 |
    | --- | --- |
    | ``production_generate_task.output_key`` | 不行：那是**成片**对象键 |
    | ``production_edit_version`` | 不行：剪辑期轨道/字幕，要 ``timeline_hash``/``timeline_schema_version``，由编辑页创建 |
    | ``production_regen_shot`` | 不行：单镜头重生成，FK 指向已存在的 ``edit_id``（鸡生蛋） |
    | **``production_workflow_step.result_ref``** | **可以**：它就是「已提交阶段的结果受控引用」，配套 ``step_key`` / ``step_version`` / ``input_hash`` 唯一键 |

    所以分镜 JSON 写对象存储，本表 ``result_ref`` 指向它——**不动 DDL**。

    唯一键 ``uk(tenant, run_id, step_key, step_version, input_hash)``
    天然幂等：同一任务同一输入重复提交只有一行。
    """

    @staticmethod
    def new_step_id(tenant_id: str, run_id: str, step_key: str, step_version: str,
                    input_hash: bytes) -> str:
        """确定性 ``step_id``（同一 ``(run, step, version, input)`` 永远同一行）。

        用确定性 ID 而不是随机 ID：重复投递时「先查后插」才能命中，
        否则会插出第二条（唯一键会撞 1062，但那会把整个事务打成失败）。
        """
        digest = hashlib.sha256(
            b"\x00".join(
                [
                    tenant_id.encode(),
                    run_id.encode(),
                    step_key.encode(),
                    step_version.encode(),
                    input_hash,
                ]
            )
        ).hexdigest()
        return f"stp_{digest[:24]}"

    async def get(
        self, session: AsyncSession, *, tenant_id: str, step_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT step_id, tenant_id, run_id, step_key, step_version,
                           status, result_ref, input_hash, created_at
                      FROM production_workflow_step
                     WHERE tenant_id = :t AND step_id = :sid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "sid": step_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def commit_result(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        step_key: str,
        step_version: str,
        input_hash: bytes,
        result_ref: str,
        workspace_id: str | None = None,
        library_id: str | None = None,
        business_node_id: str | None = None,
        model_version_id: str | None = None,
        provider_call_id: str | None = None,
        input_snapshot: dict | None = None,
        status: str = "succeeded",
    ) -> dict:
        """提交（或复用）一个步骤结果。**幂等：已存在就原样返回**。

        ``result_ref`` 是对象键（不是签名 URL）——签名 URL 会过期，
        不能落库（`37` §13.1）。
        """
        if len(input_hash) != 32:
            raise ValidationError(
                message="input_hash 必须是 32 字节",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        step_id = self.new_step_id(
            tenant_id, run_id, step_key, step_version, input_hash
        )
        existing = await self.get(session, tenant_id=tenant_id, step_id=step_id)
        if existing is not None:
            return {**existing, "reused": True}

        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO production_workflow_step (
                    step_id, tenant_id, workspace_id, library_id, run_id,
                    step_key, step_version, input_hash, input_snapshot,
                    status, result_ref, model_version_id, provider_call_id,
                    completed_lease_epoch, error_code,
                    created_at, updated_at, revision, business_node_id
                ) VALUES (
                    :sid, :t, :w, :lib, :rid,
                    :skey, :sver, :ihash, CAST(:isnap AS JSON),
                    :status, :ref, :mvid, :pcid,
                    NULL, NULL,
                    :now, :now, 1, :node
                )
                """
            ),
            {
                "sid": step_id,
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "rid": run_id,
                "skey": step_key,
                "sver": step_version,
                "ihash": input_hash,
                "isnap": _j(input_snapshot) if input_snapshot is not None else None,
                "status": status,
                "ref": result_ref,
                "mvid": model_version_id,
                "pcid": provider_call_id,
                "now": to_db_naive(now),
                "node": business_node_id,
            },
        )
        return {
            "step_id": step_id,
            "status": status,
            "result_ref": result_ref,
            "reused": False,
        }
