"""`UE-export-01`：导出执行（`complete_export`）的行为测试。

## 测什么

AS-28 原本只建 `pending` 记录，永不推进——客户端拿不到文件，也无从查进度。
`complete_export` 补上执行的那一半：登记文件 + CAS 推进到 `completed`。

测试锁住四件事：
1. **正常路径**：pending → completed，且 `export_file_id` 指向新登记的文件
2. **幂等**：已完成再调 → 返回原 `export_file_id`，不重复建文件
3. **拒绝非法状态**：`failed` 不允许被"救活"（有人干预过，应走人工）
4. **登记失败必须落 failed**：否则记录永远挂 pending，用户分不清「没跑」与「跑失败」
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from sparkrise.common.contracts.errors import ConflictError, NotFoundError
from sparkrise.modules.asset.application.exporting import complete_export

TENANT = "tnt_asset"
RECORD_ID = "exp_1"


class _Result:
    def __init__(
        self, rowcount: int = 0, rows: list[dict[str, Any]] | None = None
    ) -> None:
        self.rowcount = rowcount
        self._rows = rows or []

    def mappings(self) -> _Result:
        return self

    def first(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None

    def all(self) -> list[dict[str, Any]]:
        return self._rows

    def scalar(self) -> Any:
        return None


class _FakeSession:
    """内存导出记录 + 导出文件；CAS 与唯一键按 DDL 语义复现。"""

    def __init__(self, record: dict[str, Any] | None) -> None:
        self.record = record
        self.files: list[dict[str, Any]] = []
        self.fail_next_insert = False

    async def commit(self) -> None:  # pragma: no cover - 触到即缺陷
        raise AssertionError("服务层不得提交事务：事务边界属于调用方")

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _Result:
        sql = " ".join(str(statement).split())
        up = sql.upper()
        p = params or {}

        if up.startswith("SELECT") and "FROM ASSET_EXPORT_RECORD" in up:
            return _Result(rows=[dict(self.record)] if self.record else [])

        if up.startswith("SELECT") and "FROM ASSET_EXPORT_FILE" in up:
            for f in self.files:
                if (
                    f["tenant_id"] == p.get("t")
                    and f["object_id"] == p.get("obj")
                    and f["biz_type"] == p.get("btype")
                    and f["biz_id"] == p.get("bid")
                    and f["format"] == p.get("fmt")
                ):
                    return _Result(rows=[dict(f)])
            return _Result(rows=[])

        if up.startswith("INSERT INTO ASSET_EXPORT_FILE"):
            if self.fail_next_insert:
                self.fail_next_insert = False
                raise RuntimeError("模拟登记失败")
            self.files.append(
                {
                    "tenant_id": p["t"],
                    "export_file_id": p["fid"],
                    "object_id": p["oid"],
                    "biz_type": p["btype"],
                    "biz_id": p["bid"],
                    "format": p["fmt"],
                }
            )
            return _Result(rowcount=1)

        if up.startswith("UPDATE ASSET_EXPORT_RECORD"):
            assert self.record is not None
            if p.get("__rev") != self.record["revision"]:
                return _Result(rowcount=0)
            for expected in ("pending", "completed", "failed"):
                if f"status = '{expected}'" in sql and self.record["status"] != expected:
                    return _Result(rowcount=0)
            # CasSpec 用 a0/a1... 按 assignments 顺序编号
            for column, key in (("status", "a0"), ("export_file_id", "a1")):
                if f"{column} = :{key}" in sql and key in p:
                    self.record[column] = p[key]
            self.record["revision"] += 1
            return _Result(rowcount=1)

        raise AssertionError(f"未预期的 SQL：{sql[:160]}")


def _record(status: str = "pending", **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tenant_id": TENANT,
        "workspace_id": "ws_1",
        "record_id": RECORD_ID,
        "library_id": "lib_1",
        "content_id": None,
        "artifact_id": "art_1",
        "formats": ["mp4"],
        "ai_label": False,
        "operator": "acc_1",
        "created_at": datetime(2026, 12, 11, tzinfo=UTC),
        "updated_at": datetime(2026, 12, 11, tzinfo=UTC),
        "revision": 1,
        "command_id": "cmd_1",
        "export_file_id": None,
        "source_snapshot": {},
        "authorization_snapshot": {},
        "status": status,
        "business_node_id": "node_1",
    }
    base.update(over)
    return base


def _kwargs(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tenant_id": TENANT,
        "record_id": RECORD_ID,
        "file_key": "exports/exp_1/video.mp4",
        "size_bytes": 1024 * 1024,
    }
    base.update(over)
    return base


class TestHappyPath:
    async def test_pending_to_completed_registers_file(self) -> None:
        session = _FakeSession(_record())

        result = await complete_export(session, **_kwargs())

        assert result["status"] == "completed"
        assert result["idempotent"] is False
        file_id = result["export_file_id"]
        assert file_id

        assert session.record is not None
        assert session.record["status"] == "completed"
        assert session.record["export_file_id"] == file_id
        assert session.record["revision"] == 2, "CAS 应递增 revision"

        assert len(session.files) == 1
        f = session.files[0]
        assert f["export_file_id"] == file_id
        assert f["object_id"] == "exports/exp_1/video.mp4"
        assert f["biz_type"] == "export_record"
        assert f["biz_id"] == RECORD_ID, "文件必须挂回导出记录，不能只存 object 键"
        assert f["format"] == "mp4", "格式取自记录的 formats[0]"


class TestIdempotency:
    async def test_completed_returns_same_file(self) -> None:
        session = _FakeSession(_record(status="completed", export_file_id="exf_existing"))

        result = await complete_export(session, **_kwargs())

        assert result["idempotent"] is True
        assert result["export_file_id"] == "exf_existing"
        assert len(session.files) == 0, "幂等出口不得重复登记文件"


class TestRejections:
    async def test_failed_record_cannot_be_revived(self) -> None:
        """`failed` 说明有人干预过（或渲染器报错），不能自动重跑。"""
        session = _FakeSession(_record(status="failed"))

        with pytest.raises(ConflictError):
            await complete_export(session, **_kwargs())

    async def test_unknown_record(self) -> None:
        session = _FakeSession(None)

        with pytest.raises(NotFoundError):
            await complete_export(session, **_kwargs())

    async def test_completed_without_file_is_data_error(self) -> None:
        session = _FakeSession(_record(status="completed", export_file_id=None))

        with pytest.raises(ConflictError, match="数据异常"):
            await complete_export(session, **_kwargs())


class TestFailurePath:
    async def test_registration_failure_marks_record_failed(self) -> None:
        """登记失败必须落 `failed`——否则记录永远挂 pending。

        这是本条目被发现时的原始状态：客户端分不清「还没跑」与「跑了但失败」。
        """
        session = _FakeSession(_record())
        session.fail_next_insert = True

        with pytest.raises(ConflictError):
            await complete_export(session, **_kwargs())

        assert session.record is not None
        assert session.record["status"] == "failed", (
            "登记失败后记录必须落到 failed，不能留在 pending"
        )
