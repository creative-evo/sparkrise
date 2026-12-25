"""viral / conversation / insight / asset 剩余业务仓储。

依据（真库反查 2026-12-11）：

| 表 | 角色 | 关键约束 |
| --- | --- | --- |
| ``viral_viral_version`` | 文案改写版本 | ``uk (tenant, viral_id, version_no)`` |
| ``viral_viral_video`` | 爆款→生产交接 | ``uk (tenant, handoff_command_id)`` |
| ``conversation_conversation`` | 会话 | ``uk (tenant, owner, conversation_id)`` |
| ``conversation_conversation_turn`` | 会话轮次 | ``uk (tenant, owner, conversation_id, turn_no)`` + ``uk (tenant, run_id)`` |
| ``conversation_conversation_message`` | 会话消息 | ``uk (tenant, owner, conversation_id, seq)`` + ``uk (tenant, owner, turn_id, role)`` |
| ``insight_data_import`` | 数据导入批次 | ``uk (tenant, command_id)`` |
| ``insight_import_row_error`` | 导入行错误 | ``uk (tenant, import_id, row_no, column, error_code)`` |
| ``insight_sync_task`` | 平台数据同步 | ``uk (tenant, command_id)`` |
| ``asset_index_sync_task`` | 索引同步任务 | ``uk (…event_id)``（索引侧） |

## 五个核心设计

### 1. 版本号从 `MAX+1` 取，但**包在唯一键里兜底**

`viral_viral_version` 的 `version_no` 用 `MAX(version_no)+1`。
并发下可能取到同值，但 `uk (tenant, viral_id, version_no)` 会拦住——
**让数据库做最终裁决，而不是先加锁**。

这里的取舍与 `workflow_run` 不同：workflow 用**独立计数器行**
（避免热点行争抢），而文案版本量小，MAX+1 更简单。

### 2. 会话的「指针 + 计数」双推进

`conversation.next_message_seq` / `next_turn_no` 是**原子计数器**。

`message.seq` 与 `turn.turn_no` 都从这个计数器取值，
**不用 `MAX+1`**——会话消息高频写入，`MAX+1` 在并发下撞键概率高。

### 3. **``active_conversation_id`` 唯一**

`uk (tenant, owner, active_conversation_id)`

它只在 turn **进行中**时非 NULL，结束后置 NULL。
保证「一个用户同时只有一轮在跑」——防连点、防重复提交。

### 4. ``conversation_turn`` 的 ``context_message_ids`` + ``context_hash``

这一轮的上下文是**哪几条消息**，以及它们的 hash。

**为什么两个都要**：`context_message_ids` 是可读的清单，
`context_hash` 是可校验的指纹。消息被 redact（脱敏）后内容变了，
hash 对不上——但 id 清单还在，仍可追溯「当时用的是哪几条」。

### 5. ``insight_data_import`` 的 ``import_hash`` 去重

同一份文件重复上传（用户重试、双击）不该产生两个导入批次。

`import_hash` 由「文件对象 + 口径版本 + 平台」算得，
配合 `idx (tenant, library, import_hash)` 做去重查询。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.db_cas import CasSpec, cas_update
from sparkrise.common.observability.logging import get_logger, log_extra

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("viral.repo")

#: viral_viral 状态
VIRAL_STATUS: frozenset[str] = frozenset(
    {
        "imported", "structuring", "structured", "adapting",
        "adapted", "confirmed", "failed", "archived",
    }
)

#: viral_viral_version 状态
VERSION_STATUS: frozenset[str] = frozenset({"draft", "confirmed", "superseded"})

#: 写作风格
WRITE_STYLES: frozenset[str] = frozenset(
    {"real_life", "dramatic", "humor", "emotional", "professional", "custom"}
)

#: 爆款视频状态
VIRAL_VIDEO_STATUS: frozenset[str] = frozenset(
    {"running", "handed_off", "succeeded", "failed", "cancelled"}
)

#: 会话状态
CONVERSATION_STATUS: frozenset[str] = frozenset(
    {"active", "archived", "purging", "purged"}
)

#: 轮次状态
TURN_STATUS: frozenset[str] = frozenset(
    {"accepted", "running", "succeeded", "failed", "cancelled"}
)

#: 消息角色
MESSAGE_ROLES: frozenset[str] = frozenset({"user", "assistant", "system", "tool"})

#: 消息状态
MESSAGE_STATUS: frozenset[str] = frozenset(
    {"streaming", "completed", "failed", "redacted"}
)

#: 导入状态
IMPORT_STATUS: frozenset[str] = frozenset(
    {"parsing", "parsed", "importing", "succeeded", "failed", "cancelled"}
)

#: 同步任务状态
SYNC_STATUS: frozenset[str] = frozenset(
    {"running", "succeeded", "failed", "cancelled"}
)


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _j(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        default=lambda o: o.isoformat() if isinstance(o, datetime) else str(o),
    )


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


def _hash32(data: Any) -> bytes:
    raw = data if isinstance(data, (bytes, bytearray)) else _j(data).encode("utf-8")
    return hashlib.sha256(raw).digest()


def _md5_16(value: str) -> str:
    """``varchar(32)`` 字段的默认值占位（如 write_style）。"""
    return value[:32]


# ---------------------------------------------------------------------------
# viral 文案版本
# ---------------------------------------------------------------------------



class ViralVersionRepository:
    """爆款文案改写版本（``version_no`` 从 MAX+1 取，唯一键兜底）。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        viral_id: str,
        business_node_id: str,
        adapted_script: str,
        input_payload: dict,
        source_snapshot: dict,
        write_style: str = "real_life",
        target_platform: str = "douyin",
        knowledge_ids: list[str] | None = None,
        producible: bool = False,
        model_version_id: str | None = None,
        model_snapshot: dict | None = None,
        prompt_version_id: str | None = None,
        workflow_version_id: str | None = None,
    ) -> dict:
        """建一个改写版本。

        ## ``version_no`` 用 ``MAX+1``，但**靠唯一键兜底**

        文案版本量小，MAX+1 足够；并发撞键由
        ``uk (tenant, viral_id, version_no)`` 拦住，重试即可。

        ## ``input_hash`` 由服务端算

        供「同一输入是否已生成过」的幂等判断。
        """
        if write_style not in WRITE_STYLES:
            raise ValidationError(
                message=f"非法 write_style {write_style}；允许 {sorted(WRITE_STYLES)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not adapted_script or not adapted_script.strip():
            raise ValidationError(
                message="adapted_script 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if not target_platform.strip():
            raise ValidationError(
                message="target_platform 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        maxv = (
            await session.execute(
                text(
                    "SELECT COALESCE(MAX(version_no), 0) FROM viral_viral_version"
                    " WHERE tenant_id = :t AND viral_id = :v"
                ),
                {"t": tenant_id, "v": viral_id},
            )
        ).scalar_one()
        vno = int(maxv) + 1

        vid = _new_id("vver")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO viral_viral_version ("
                " tenant_id, workspace_id, version_id, viral_id, library_id,"
                " version_no, adapted_script, write_style, target_platform,"
                " knowledge_ids, producible, created_at, updated_at, revision,"
                " model_version_id, model_snapshot, prompt_version_id,"
                " workflow_version_id, input_hash, source_snapshot,"
                " confirmed_by, confirmed_at, status, business_node_id"
                ") VALUES ("
                " :t, :w, :vid, :viral, :lib,"
                " :vno, :script, :wstyle, :tplat,"
                " CAST(:kids AS JSON), :prod, :now, :now, 1,"
                " :mvid, CAST(:msnap AS JSON), :pvid,"
                " :wvid, :ihash, CAST(:ssnap AS JSON),"
                " NULL, NULL, 'draft', :node)"
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "vid": vid,
                "viral": viral_id,
                "lib": library_id,
                "vno": vno,
                "script": adapted_script,
                "wstyle": write_style,
                "tplat": target_platform[:512],
                "kids": _j(knowledge_ids or []),
                "prod": 1 if producible else 0,
                "now": to_db_naive(now),
                "mvid": model_version_id,
                "msnap": _j(model_snapshot or {}),
                "pvid": prompt_version_id,
                "wvid": workflow_version_id,
                "ihash": _hash32(input_payload),
                "ssnap": _j(source_snapshot),
                "node": business_node_id,
            },
        )
        return {
            "version_id": vid,
            "version_no": vno,
            "status": "draft",
            "revision": 1,
        }

    async def confirm(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        version_id: str,
        confirmed_by: str,
        expected_revision: int,
    ) -> None:
        """确认版本。

        **确认后版本不可再改**——改文案必须发新版本。
        同时把同 viral 的其他 confirmed 版本置 ``superseded``。
        """
        if not confirmed_by.strip():
            raise ValidationError(
                message="confirmed_by 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        row = (
            await session.execute(
                text(
                    "SELECT viral_id FROM viral_viral_version"
                    " WHERE tenant_id = :t AND version_id = :v"
                ),
                {"t": tenant_id, "v": version_id},
            )
        ).scalar()
        if row is None:
            raise NotFoundError(message="版本不存在")

        now = datetime.now(UTC)
        # 旧 confirmed 版本退役
        await session.execute(
            text(
                "UPDATE viral_viral_version SET status = 'superseded',"
                " updated_at = :now, revision = revision + 1"
                " WHERE tenant_id = :t AND viral_id = :viral AND status = 'confirmed'"
            ),
            {"t": tenant_id, "viral": row, "now": to_db_naive(now)},
        )
        await cas_update(
            session,
            CasSpec(
                table="viral_viral_version",
                scope={"tenant_id": tenant_id, "version_id": version_id},
                assignments={
                    "status": "confirmed",
                    "confirmed_by": confirmed_by,
                    "confirmed_at": to_db_naive(now),
                },
                extra_where=["status = 'draft'"],
            ),
            expected_revision=expected_revision,
            conflict_message="版本不是 draft 状态或已被修改",
        )

    async def get_confirmed(
        self, session: AsyncSession, *, tenant_id: str, viral_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT version_id, version_no, adapted_script, write_style,"
                    " target_platform, producible, confirmed_by, confirmed_at,"
                    " status, revision"
                    "  FROM viral_viral_version"
                    " WHERE tenant_id = :t AND viral_id = :v AND status = 'confirmed'"
                    " ORDER BY version_no DESC LIMIT 1"
                ),
                {"t": tenant_id, "v": viral_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def list_versions(
        self, session: AsyncSession, *, tenant_id: str, viral_id: str
    ) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT version_id, version_no, status, write_style,"
                    " producible, confirmed_at, created_at"
                    "  FROM viral_viral_version"
                    " WHERE tenant_id = :t AND viral_id = :v"
                    " ORDER BY version_no DESC"
                ),
                {"t": tenant_id, "v": viral_id},
            )
        ).mappings().all()
        return [{**dict(r), "created_at": ensure_utc(r["created_at"])} for r in rows]



class ViralVideoRepository:
    """爆款转生产交接（``handoff_command_id`` 幂等）。"""

    async def handoff(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        viral_id: str,
        business_node_id: str,
        handoff_command_id: str,
        source_revision: int,
        version_id: str | None = None,
        production_run_ref: str | None = None,
        task_id: str | None = None,
    ) -> dict:
        """从爆款版本发起生产（交接给 production 模块）。

        ``uk (tenant, handoff_command_id)`` 幂等——**连点不能生成两条视频**。
        """
        if not handoff_command_id.strip():
            raise ValidationError(
                message="handoff_command_id 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if source_revision < 1:
            raise ValidationError(
                message="source_revision 必须 >= 1",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        existing = (
            await session.execute(
                text(
                    "SELECT vv_id, status, revision FROM viral_viral_video"
                    " WHERE tenant_id = :t AND handoff_command_id = :c LIMIT 1"
                ),
                {"t": tenant_id, "c": handoff_command_id},
            )
        ).mappings().first()
        if existing:
            return {
                "vv_id": str(existing["vv_id"]),
                "status": str(existing["status"]),
                "revision": int(existing["revision"]),
                "created": False,
            }

        vvid = _new_id("vv")
        now = datetime.now(UTC)
        await session.execute(
            text(
                "INSERT INTO viral_viral_video ("
                " tenant_id, workspace_id, library_id, vv_id, viral_id,"
                " version_id, task_id, status, error_code, created_at,"
                " updated_at, revision, handoff_command_id, source_revision,"
                " production_run_ref, last_event_revision, business_node_id"
                ") VALUES ("
                " :t, :w, :lib, :vvid, :viral,"
                " :ver, :task, 'running', '', :now,"
                " :now, 1, :cmd, :srev,"
                " :prun, 0, :node)"
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "vvid": vvid,
                "viral": viral_id,
                "ver": version_id,
                "task": task_id,
                "now": to_db_naive(now),
                "cmd": handoff_command_id,
                "srev": source_revision,
                "prun": production_run_ref,
                "node": business_node_id,
            },
        )
        return {
            "vv_id": vvid,
            "status": "running",
            "revision": 1,
            "created": True,
        }

    async def update_status(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        vv_id: str,
        status: str,
        expected_revision: int,
        task_id: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """更新交接状态。

        ``last_event_revision`` 记录已处理到生产的第几版——
        防止生产多次回调时重复推进。
        """
        if status not in VIRAL_VIDEO_STATUS:
            raise ValidationError(
                message=f"非法 status {status}；允许 {sorted(VIRAL_VIDEO_STATUS)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        assignments: dict[str, Any] = {"status": status, "error_code": error_code}
        if task_id is not None:
            assignments["task_id"] = task_id
        spec = CasSpec(
            table="viral_viral_video",
            scope={"tenant_id": tenant_id, "vv_id": vv_id},
            assignments=assignments,
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="交接记录已被修改",
        )


# ---------------------------------------------------------------------------
# conversation
# ---------------------------------------------------------------------------




class ViralRepository:
    """爆款素材（``viral_viral``）——**结构化的对标内容**。

    ## 与 ``viral_viral_version`` 的分工

    | 表 | 角色 |
    | --- | --- |
    | ``viral_viral`` | 素材本身：来源、结构拆解、钩子、合规确认 |
    | ``viral_viral_version`` | 改写产出：一版一版文案，确认后才用于生产 |

    一个素材可以有多个改写版本，但只有 ``status='confirmed'`` 的能交接生产。

    ## ``source_hash`` 与 ``source_revision``

    ``source_revision`` 参与乐观并发（用户编辑期间同一份素材不能并发改）；
    ``source_hash`` 是内容指纹，供「导入去重」与「改没改」判断。

    ## ``compliance_confirmed`` / ``infringement_risk``

    爆款改写是**版权敏感**操作：
    - ``compliance_confirmed``：用户显式确认「我确认合规使用」
    - ``infringement_risk``：系统判定有侵权风险

    两个都是必须项——没有用户确认不能进生产，
    有侵权风险标记时前端必须醒目提示。
    """

    async def import_source(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        import_type: str,
        structure: dict,
        hooks: list[dict],
        rights_declaration: dict,
        source_url: str | None = None,
        source_key: str | None = None,
        source_text: str | None = None,
        source_object_id: str | None = None,
        compliance_confirmed: bool = False,
        infringement_risk: bool = False,
    ) -> dict:
        """导入一条爆款素材。

        ## ``import_type`` 决定哪个来源字段必填

        | type | 必填 |
        | --- | --- |
        | ``url`` | ``source_url`` |
        | ``text`` | ``source_text`` |
        | ``object`` | ``source_object_id`` |

        ## ``rights_declaration`` 必填

        用户对这份素材的**权利声明**（自有 / 已授权 / 公开内容等）。
        没有声明就不能导入——这是版权合规的第一道门。
        """
        if import_type not in {"url", "text", "object"}:
            raise ValidationError(
                message=f"非法 import_type {import_type}；允许 url/text/object",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if import_type == "url" and not (source_url and source_url.strip()):
            raise ValidationError(
                message="import_type=url 时 source_url 必填",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if import_type == "text" and not (source_text and source_text.strip()):
            raise ValidationError(
                message="import_type=text 时 source_text 必填",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if import_type == "object" and not (source_object_id and source_object_id.strip()):
            raise ValidationError(
                message="import_type=object 时 source_object_id 必填",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not rights_declaration:
            raise ValidationError(
                message="rights_declaration 不能为空（版权合规第一道门）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if not structure:
            raise ValidationError(
                message="structure 不能为空（爆款结构拆解是核心产出）",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        vid = _new_id("viral")
        now = datetime.now(UTC)
        shash = _hash32(
            {
                "url": source_url,
                "key": source_key,
                "text": source_text,
                "object": source_object_id,
            }
        )
        await session.execute(
            text(
                "INSERT INTO viral_viral ("
                " tenant_id, workspace_id, viral_id, library_id, source_url,"
                " import_type, source_key, source_text, structure_json, hooks,"
                " adapted_script, status, degrades, compliance_confirmed,"
                " infringement_risk, error_code, created_at, updated_at,"
                " revision, source_revision, source_hash, rights_declaration,"
                " workflow_run_id, last_run_version, source_object_id,"
                " current_version_id, deleted_at, business_node_id"
                ") VALUES ("
                " :t, :w, :vid, :lib, :url,"
                " :itype, :skey, :stext, CAST(:struct AS JSON),"
                " CAST(:hooks AS JSON),"
                " NULL, 'imported', CAST('[]' AS JSON), :cconf,"
                " :irisk, NULL, :now, :now,"
                " 1, 1, :shash, CAST(:rights AS JSON),"
                " NULL, 0, :oid,"
                " NULL, NULL, :node)"
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "vid": vid,
                "lib": library_id,
                "url": source_url[:1024] if source_url else None,
                "itype": import_type,
                "skey": source_key[:1024] if source_key else None,
                "stext": source_text,
                "struct": _j(structure),
                "hooks": _j(hooks),
                "cconf": 1 if compliance_confirmed else 0,
                "irisk": 1 if infringement_risk else 0,
                "now": to_db_naive(now),
                "shash": shash,
                "rights": _j(rights_declaration),
                "oid": source_object_id,
                "node": business_node_id,
            },
        )
        return {
            "viral_id": vid,
            "status": "imported",
            "source_hash": shash.hex(),
            "revision": 1,
        }

    async def mark_structured(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        viral_id: str,
        expected_revision: int,
        expected_source_revision: int,
        structure: dict,
        hooks: list[dict],
        degrades: list[dict] | None = None,
        workflow_run_id: str | None = None,
    ) -> None:
        """结构拆解完成。

        ## 双版本守卫

        | 守卫 | 防什么 |
        | --- | --- |
        | ``revision`` | 行被并发改过 |
        | ``source_revision`` | **素材内容被改了**——旧的结构拆解已失效 |

        第二个是关键：用户在结构拆解跑的过程中改了原素材，
        跑完的结构就不对了。``source_revision`` 递增后旧任务回写被拒。
        """
        if not structure:
            raise ValidationError(
                message="structure 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        assignments: dict[str, Any] = {
            "status": "structured",
            "structure_json": _j(structure),
            "hooks": _j(hooks),
            "degrades": _j(degrades or []),
        }
        if workflow_run_id is not None:
            assignments["workflow_run_id"] = workflow_run_id
        spec = CasSpec(
            table="viral_viral",
            scope={"tenant_id": tenant_id, "viral_id": viral_id},
            assignments=assignments,
            extra_where=[
                "source_revision = :__srev",
                "status IN ('imported', 'structuring')",
            ],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        params["__srev"] = expected_source_revision
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="素材已变更或状态不允许写入结构结果",
                reason=ReasonCode.REVISION_CONFLICT,
            )

    async def confirm_compliance(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        viral_id: str,
        expected_revision: int,
    ) -> None:
        """用户确认合规使用。

        **这是进生产前的硬门槛**——没有确认不能交接。

        ``infringement_risk`` 不阻止确认（用户可能已获授权），
        但会一直被前端展示，直到素材被替换。
        """
        spec = CasSpec(
            table="viral_viral",
            scope={"tenant_id": tenant_id, "viral_id": viral_id},
            assignments={"compliance_confirmed": 1},
            extra_where=["compliance_confirmed = 0"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="已确认过或已被修改",
        )

    async def set_current_version(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        viral_id: str,
        version_id: str,
        expected_revision: int,
    ) -> None:
        """指向当前使用的改写版本（指针后置）。

        ``viral_viral.current_version_id`` 与
        ``viral_viral_version.viral_id`` 互为引用，这里只移动指针，
        不删任何版本。
        """
        spec = CasSpec(
            table="viral_viral",
            scope={"tenant_id": tenant_id, "viral_id": viral_id},
            assignments={"current_version_id": version_id, "status": "confirmed"},
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="素材已被修改",
        )

    async def get(
        self, session: AsyncSession, *, tenant_id: str, viral_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    "SELECT viral_id, library_id, source_url, import_type,"
                    " source_key, structure_json, hooks, adapted_script, status,"
                    " degrades, compliance_confirmed, infringement_risk,"
                    " error_code, source_revision, source_hash,"
                    " rights_declaration, workflow_run_id, last_run_version,"
                    " source_object_id, current_version_id, deleted_at,"
                    " business_node_id, created_at, revision"
                    "  FROM viral_viral"
                    " WHERE tenant_id = :t AND viral_id = :v"
                ),
                {"t": tenant_id, "v": viral_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in ("structure_json", "hooks", "degrades", "rights_declaration"):
            d[k] = _json_out(d[k])
        d["source_hash"] = (
            bytes(d["source_hash"]).hex() if d["source_hash"] else None
        )
        d["created_at"] = ensure_utc(d["created_at"])
        d["deleted_at"] = (
            ensure_utc(d["deleted_at"]) if d["deleted_at"] else None
        )
        return d

    async def bind_workflow_run(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        viral_id: str,
        workflow_run_id: str,
    ) -> None:
        """把受理建出的分析 run 绑定到素材（`VR-01`：viral + run 同 UoW）。

        ``workflow_run_id`` 只绑一次：``WHERE workflow_run_id IS NULL`` 是 CAS。
        重复绑同一个 run（幂等重放/老记录补建）放行；绑到另一个 run 拒绝——
        否则同一素材会出现两个「权威分析 run」，前端追踪到哪个都可能过期。
        """
        if not workflow_run_id or not workflow_run_id.strip():
            raise ValidationError(
                message="workflow_run_id 不能为空",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                "UPDATE viral_viral"
                "   SET workflow_run_id = :rid, updated_at = :now,"
                "       revision = revision + 1"
                " WHERE tenant_id = :t AND viral_id = :v"
                "   AND workflow_run_id IS NULL AND deleted_at IS NULL"
            ),
            {
                "rid": workflow_run_id,
                "now": to_db_naive(now),
                "t": tenant_id,
                "v": viral_id,
            },
        )
        if (result.rowcount or 0) == 1:
            return
        row = (
            await session.execute(
                text(
                    "SELECT workflow_run_id, deleted_at FROM viral_viral"
                    " WHERE tenant_id = :t AND viral_id = :v"
                ),
                {"t": tenant_id, "v": viral_id},
            )
        ).mappings().first()
        if row is None:
            raise NotFoundError(message="素材不存在")
        if row["deleted_at"] is not None:
            raise ConflictError(
                message="素材已删除，不能绑定分析 run",
                reason=ReasonCode.REVISION_CONFLICT,
            )
        if str(row["workflow_run_id"] or "") != workflow_run_id:
            raise ConflictError(
                message="素材已绑定其他分析 run",
                reason=ReasonCode.REVISION_CONFLICT,
            )

    async def get_source_material(
        self,
        session: AsyncSession, *, tenant_id: str, viral_id: str
    ) -> dict | None:
        """分析 run 执行器用的**专用输入读取**（含 ``source_text``）。

        `get()` 的投影刻意不带原文（DTO 不外泄原文）；但拆解 run 必须拿到它。
        单独一个方法而不是把 ``source_text`` 塞进 ``get()``：调用方一眼能看出
        谁读了用户原文（只有本模块执行器）。
        """
        row = (
            await session.execute(
                text(
                    "SELECT viral_id, workspace_id, library_id, business_node_id,"
                    " import_type, status, revision, source_revision, source_url,"
                    " source_key, source_text, source_object_id,"
                    " workflow_run_id, deleted_at"
                    "  FROM viral_viral"
                    " WHERE tenant_id = :t AND viral_id = :v"
                ),
                {"t": tenant_id, "v": viral_id},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def find_by_source(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        source_url: str | None = None,
        source_key: str | None = None,
        source_text: str | None = None,
        source_object_id: str | None = None,
    ) -> dict | None:
        """按来源指纹查同一份素材（**导入去重**）。

        素材表没有 command 列，``source_hash`` 就是「同一份来源」的指纹：
        同一库内重复导入同一来源，应返回原记录而不是建第二条。

        指纹公式必须与 ``import_source`` 内完全一致，所以放在仓储里算，
        不让路由层复制一份 ``_hash32``——那样公式一改就静默失配。
        """
        shash = _hash32(
            {
                "url": source_url,
                "key": source_key,
                "text": source_text,
                "object": source_object_id,
            }
        )
        row = (
            await session.execute(
                text(
                    "SELECT viral_id, status, revision FROM viral_viral"
                    " WHERE tenant_id = :t AND library_id = :lib"
                    "   AND source_hash = :h AND deleted_at IS NULL"
                    " ORDER BY created_at DESC LIMIT 1"
                ),
                {"t": tenant_id, "lib": library_id, "h": shash},
            )
        ).mappings().first()
        return dict(row) if row else None

    async def begin_adapting(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        viral_id: str,
        expected_revision: int,
        expected_source_revision: int,
    ) -> None:
        """把素材推进到 ``adapting``（改写任务已受理，版本尚未产出）。

        ## 双版本守卫与 ``mark_structured`` 同源

        ``source_revision`` 变了说明素材内容被改过，这次改写的输入已失效，
        旧任务不该再把结果写回来。

        ``status IN (...)`` 白名单而不是排除法：状态机只允许从已结构化/
        已改写/刚导入三种状态发起改写，``confirmed``/``archived`` 一律拒绝——
        确认过的素材再改写会让已交接生产的输入和当前版本对不上。
        """
        spec = CasSpec(
            table="viral_viral",
            scope={"tenant_id": tenant_id, "viral_id": viral_id},
            assignments={"status": "adapting"},
            extra_where=[
                "source_revision = :__srev",
                "status IN ('imported', 'structured', 'adapted')",
            ],
        )
        sql, params = spec.build(expected_revision=expected_revision)
        params["__srev"] = expected_source_revision
        result = await session.execute(text(sql), params)
        if (result.rowcount or 0) != 1:
            raise ConflictError(
                message="素材已变更或当前状态不允许发起改写",
                reason=ReasonCode.REVISION_CONFLICT,
            )

    async def soft_delete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        viral_id: str,
        expected_revision: int,
    ) -> None:
        """软删（保留原文供审计，不物理删）。"""
        spec = CasSpec(
            table="viral_viral",
            scope={"tenant_id": tenant_id, "viral_id": viral_id},
            assignments={
                "deleted_at": to_db_naive(datetime.now(UTC)),
                "status": "archived",
            },
            extra_where=["deleted_at IS NULL"],
        )
        await cas_update(
            session, spec, expected_revision=expected_revision,
            conflict_message="素材已删除或已被修改",
        )
