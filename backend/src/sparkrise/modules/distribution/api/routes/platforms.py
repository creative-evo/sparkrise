"""distribution 平台账号路由（DS-01 / DS-02 / DS-07）。

| ID | 方法/路径 | 本文件 |
| --- | --- | --- |
| DS-01 | ``GET/POST /platform-accounts`` | ✅ 202 受控授权启动 |
| DS-02 | ``POST /platform-accounts/{id}/revocations`` | ✅ 确认 + If-Match |
| DS-07 | ``PATCH /platform-accounts/{id}/sync-policy`` | ✅ 三能力交集 |

## 凭据永不出现在响应里

``platform_account.secret_ref`` / ``key_id`` 与
``credential_version.ciphertext`` 都是**凭据或指向凭据的引用**。
响应模型里一律没有这些字段：列表用显式 SELECT 列白名单，
不 ``SELECT *``——多一列就可能把密钥材料带出去。
"""

from __future__ import annotations

import json
from datetime import datetime, time
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Header, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.contracts.revision import RevisionInt
from sparkrise.modules.distribution.infrastructure.persistence.repositories import (
    PlatformAccountRepository,
)

from .deps import current_scope

router = APIRouter(prefix="/api/v1/distribution", tags=["distribution"])

#: 账号列表的**列白名单**（不含 secret_ref / key_id）
_ACCOUNT_COLUMNS = (
    "pa_id, platform, external_account_id, auth_status, auth_expire,"
    " sync_frequency, sync_status, sync_time_of_day, timezone,"
    " api_available, rpa_enabled, scopes, credential_version, revision,"
    " created_at"
)


# ---------------------------------------------------------------------------
# 模型
# ---------------------------------------------------------------------------


class PlatformAccountView(BaseModel):
    """平台账号视图。**无 secret_ref / key_id / ciphertext**。"""

    model_config = ConfigDict(extra="forbid")

    pa_id: str
    platform: str
    external_account_id: str
    auth_status: str
    auth_expire: datetime | None
    sync_frequency: str
    sync_status: str
    sync_time_of_day: str
    timezone: str
    api_available: bool
    rpa_enabled: bool
    scopes: list[str]
    credential_version: int
    revision: RevisionInt
    created_at: datetime


class PlatformAccountListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[PlatformAccountView]


class BindRequest(BaseModel):
    """DS-01 POST：受控授权启动。

    ``secret_ref`` / ``key_id`` 是**只写**字段：
    客户端提交凭据引用，服务端不回声任何凭据内容。
    """

    model_config = ConfigDict(extra="forbid")

    platform: str = Field(min_length=1, max_length=32)
    external_account_id: str = Field(min_length=1, max_length=191)
    secret_ref: str = Field(min_length=1, max_length=255)
    key_id: str = Field(min_length=1, max_length=128)
    auth_expire: datetime | None = None
    scopes: list[str] = Field(default_factory=list)
    sync_frequency: Literal["manual", "hourly", "every_6h", "daily"] = "daily"
    sync_time_of_day: str = Field(default="08:00", pattern=r"^\d{2}:\d{2}$")
    timezone: str = Field(default="Asia/Shanghai", max_length=512)
    api_available: bool = True
    rpa_enabled: bool = False


class BindView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pa_id: str
    auth_status: str
    status: str
    note: str


class RevokeRequest(BaseModel):
    """DS-02：撤权需要**显式确认**（外部副作用）。"""

    model_config = ConfigDict(extra="forbid")

    confirm: bool
    reason_code: str | None = Field(default=None, max_length=64)


class RevokeView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pa_id: str
    auth_status: str
    accepted: bool
    note: str


class SyncPolicyRequest(BaseModel):
    """DS-07：只登记同步频率，不排产。

    ## 枚举是**闭集**，不是自由字符串

    `26` §2391 / `31` §37 / `03` §371 三处一致：``manual|hourly|every_6h|daily``。
    早期只给了 ``max_length=32``，于是 ``"dailly"``/``"Daily"``/``"every6h"``
    都能落库，调度器按未知值静默不跑——用户以为打开了同步，其实什么都没发生。

    ## ``time_of_day`` 只在 ``daily`` 时成立

    `31` §37：「daily 必须 HH:mm 本地时间 + IANA timezone；hourly/every_6h
    按 UTC 整小时对齐，**不接 time_of_day 并拒绝混传**」。
    所以 ``hourly``/``every_6h``/``manual`` 带 ``sync_time_of_day`` 直接 422，
    不做「静默忽略」——静默忽略会让调用方一直以为自己设置生效了。
    """

    model_config = ConfigDict(extra="forbid")

    sync_frequency: Literal["manual", "hourly", "every_6h", "daily"]
    #: ``daily`` 必填；其余频率不得出现（拒绝混传）
    sync_time_of_day: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    #: IANA 时区名（``Asia/Shanghai``）。``UTC`` 合法。
    timezone: str = Field(min_length=1, max_length=512)

    @field_validator("timezone")
    @classmethod
    def _check_iana(cls, v: str) -> str:
        """必须是 **IANA 时区名**，不是 ``+08:00`` 这种偏移。

        用 ``zoneinfo`` 真解析一次：偏移量字符串无法表达夏令时，
        存进库后在跨季节的租户上会算错同步时刻（差一小时，且只在换季那天暴露）。
        """
        try:
            ZoneInfo(v)
        except Exception:
            raise ValueError(
                "timezone 必须是 IANA 时区名（如 Asia/Shanghai），不接受 +08:00 偏移"
            ) from None
        return v

    @model_validator(mode="after")
    def _freq_time_of_day(self) -> "SyncPolicyRequest":
        if self.sync_frequency == "daily":
            if self.sync_time_of_day is None:
                raise ValueError("daily 频次必须提供 sync_time_of_day（HH:mm）")
            hh, mm = self.sync_time_of_day.split(":")
            if not (0 <= int(hh) <= 23 and 0 <= int(mm) <= 59):
                raise ValueError("sync_time_of_day 必须是合法的 HH:mm")
        elif self.sync_time_of_day is not None:
            raise ValueError(
                f"{self.sync_frequency} 不接受 sync_time_of_day（只有 daily 用本地时刻）"
            )
        return self


def _hhmm(value: Any) -> str:
    """``TIME`` 列在不同驱动下是 ``time`` 或 ``timedelta``，统一成 HH:MM。"""
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, datetime):
        return value.strftime("%H:%M")
    seconds = int(getattr(value, "total_seconds", lambda: 0)())
    return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}"


def _scopes(raw: Any) -> list[str]:
    """``scopes`` 是 JSON 列：驱动可能给 list 也可能给字符串。"""
    if isinstance(raw, list):
        return [str(s) for s in raw]
    if isinstance(raw, (bytes, bytearray)):
        raw = raw.decode("utf-8", "replace")
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except ValueError:
            return []
        return [str(s) for s in parsed] if isinstance(parsed, list) else []
    return []


def _view(row: dict[str, Any]) -> PlatformAccountView:
    """仓储行 → 响应模型（字段白名单）。"""
    return PlatformAccountView(
        pa_id=str(row["pa_id"]),
        platform=str(row["platform"]),
        external_account_id=str(row["external_account_id"]),
        auth_status=str(row["auth_status"]),
        auth_expire=row.get("auth_expire"),
        sync_frequency=str(row["sync_frequency"]),
        sync_status=str(row["sync_status"]),
        sync_time_of_day=_hhmm(row["sync_time_of_day"]),
        timezone=str(row["timezone"]),
        api_available=bool(row["api_available"]),
        rpa_enabled=bool(row["rpa_enabled"]),
        scopes=_scopes(row.get("scopes")),
        credential_version=int(row["credential_version"]),
        revision=int(row["revision"]),
        created_at=row["created_at"],
    )


def _parse_hhmm(value: str) -> time:
    try:
        hh, mm = value.split(":")
        return time(int(hh), int(mm))
    except (ValueError, TypeError):
        raise ValidationError(
            message="sync_time_of_day 必须是 HH:MM",
            reason=ReasonCode.VALIDATION_FAILED,
        ) from None


def _revision_from(if_match: str | None, current: int) -> int:
    """``If-Match`` 优先；未带时退化为当前 revision。

    退化为当前值仍然安全：CAS 用 ``WHERE revision = :rev``，
    并发窗口内被人改过就会 409，不会静默覆盖。
    """
    if if_match is None:
        return current
    try:
        return int(if_match.strip().strip('"'))
    except ValueError:
        raise ValidationError(
            message="If-Match 必须是整数 revision",
            reason=ReasonCode.VALIDATION_FAILED,
        ) from None


# ---------------------------------------------------------------------------
# DS-01 平台账号列表 / 绑定
# ---------------------------------------------------------------------------


@router.get("/platform-accounts", response_model=PlatformAccountListResponse)
async def list_platform_accounts(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> PlatformAccountListResponse:
    """DS-01 GET：本租户（已选库时限定该库）的平台账号。"""
    from sqlalchemy import text

    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    # DS-01_get 按 `31:135` 只要求「customer 当前 scope」，不要求 account_manage：
    # `31:393` 原文「planner 仍可 publish 已授权账号，不能重绑 Token」——
    # 若这里强制 account_manage，客侧唯一有 publish 的 planner 就打不开列表，
    # `/publish`、`/auth` 对他完全不可用（实测红块「无权执行该操作」）。
    # 仍保留一道闸：「能发布」或「能管理授权」二者之一，避免完全不设限。
    scope.require("publish", "account_manage")

    wheres = ["tenant_id = :t", "revoked_at IS NULL"]
    params: dict[str, Any] = {"t": scope.tenant_id, "lim": limit}
    if scope.library_id:
        wheres.append("library_id = :lib")
        params["lib"] = scope.library_id

    state = request.app.state.sr
    async with session_scope(state.engine) as db:
        rows = (
            await db.execute(
                text(
                    f"SELECT {_ACCOUNT_COLUMNS} FROM distribution_platform_account"
                    f" WHERE {' AND '.join(wheres)}"
                    " ORDER BY created_at DESC LIMIT :lim"
                ),
                params,
            )
        ).mappings().all()
        await db.commit()

    items = []
    for r in rows:
        d = dict(r)
        d["scopes"] = _scopes(d["scopes"])
        items.append(_view(d))
    return PlatformAccountListResponse(items=items)


@router.post("/platform-accounts", response_model=BindView, status_code=202)
async def bind_platform_account(
    body: BindRequest, request: Request
) -> BindView:
    """DS-01 POST：绑定外部平台账号并启动受控授权（202）。

    202 而不是 201：这里完成的是「登记授权意图 + 指向 Secret」，
    平台侧授权是否可用由后台校验（token 可用性、scope 回读）。

    重复绑定直接 409——`uk (tenant, library, platform, external_account_id)`
    保证同一平台账号不会在库内绑出两条（会串号）。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage")
    library_id = scope.require_library()

    repo = PlatformAccountRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        created = await repo.bind(
            db,
            tenant_id=scope.tenant_id,
            workspace_id=scope.require_workspace(),
            library_id=library_id,
            business_node_id=scope.node_id,
            platform=body.platform,
            external_account_id=body.external_account_id,
            secret_ref=body.secret_ref,
            key_id=body.key_id,
            auth_expire=body.auth_expire,
            scopes=body.scopes,
            sync_frequency=body.sync_frequency,
            sync_time_of_day=_parse_hhmm(body.sync_time_of_day),
            timezone=body.timezone,
            api_available=body.api_available,
            rpa_enabled=body.rpa_enabled,
        )
        await db.commit()

    return BindView(
        pa_id=str(created["pa_id"]),
        auth_status=str(created["auth_status"]),
        status="authorization_started",
        note="授权校验在后台执行；未拿到有效凭据前不会外发内容",
    )


# ---------------------------------------------------------------------------
# DS-02 撤权
# ---------------------------------------------------------------------------


@router.post(
    "/platform-accounts/{pa_id}/revocations",
    response_model=RevokeView,
    status_code=202,
)
async def revoke_platform_account(
    pa_id: str,
    body: RevokeRequest,
    request: Request,
    response: Response,
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> RevokeView:
    """DS-02：撤销平台授权（**停新外发，不追回已发出的**）。

    已提交到平台的请求以回执为准——撤权不等于平台已删稿，
    所以提示里明确要求「先查回执」。
    """
    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage")

    if not body.confirm:
        raise ValidationError(
            message="撤权需要显式确认（confirm=true）",
            reason=ReasonCode.VALIDATION_FAILED,
        )

    repo = PlatformAccountRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, pa_id=pa_id)
        if row is None:
            raise NotFoundError(message="平台账号不存在")
        if row["auth_status"] == "revoked":
            await db.commit()
            response.status_code = 200
            return RevokeView(
                pa_id=pa_id,
                auth_status="revoked",
                accepted=False,
                note="该账号此前已撤销，未重复执行",
            )
        await repo.revoke(
            db,
            tenant_id=scope.tenant_id,
            pa_id=pa_id,
            expected_revision=_revision_from(if_match, int(row["revision"])),
        )
        await db.commit()

    return RevokeView(
        pa_id=pa_id,
        auth_status="revoked",
        accepted=True,
        note="已停止新的外发；在途请求请按平台回执核对，勿直接重发",
    )


# ---------------------------------------------------------------------------
# DS-07 同步策略
# ---------------------------------------------------------------------------


@router.patch(
    "/platform-accounts/{pa_id}/sync-policy",
    response_model=PlatformAccountView,
)
async def update_sync_policy(
    pa_id: str,
    body: SyncPolicyRequest,
    request: Request,
    if_match: str | None = Header(default=None, alias="If-Match"),
) -> PlatformAccountView:
    """DS-07：只登记同步频率/时刻/时区（**不在这里排产**）。

    `03` §2 要求 ``account_manage`` ∩ ``publish`` ∩ ``data_view_export``。
    改同步策略会同时影响外发节奏与数据口径，三者缺一不可。

    真正的调度由稳定窗口 + 租约去重实现，本接口只写策略字段。
    """
    from sqlalchemy import text

    from sparkrise.common.db import session_scope

    scope = current_scope(request)
    scope.require("account_manage", "publish", "data_view_export")

    repo = PlatformAccountRepository()
    state = request.app.state.sr

    async with session_scope(state.engine) as db:
        row = await repo.get(db, tenant_id=scope.tenant_id, pa_id=pa_id)
        if row is None:
            raise NotFoundError(message="平台账号不存在")
        if row.get("revoked_at") is not None:
            raise ConflictError(message="账号已撤销，不能再改同步策略")

        expected = _revision_from(if_match, int(row["revision"]))
        # 非 daily 频次不写时刻列（DB 是 NOT NULL，保留现值即可）；
        # 契约 `31` §37 只要求 daily 带 HH:mm
        stod = (
            _parse_hhmm(body.sync_time_of_day)
            if body.sync_time_of_day is not None
            else _parse_hhmm(_hhmm(row["sync_time_of_day"]))
        )
        # 仓储没有「改同步策略」方法；直接 CAS，逻辑与 cas_update 等价：
        # revision 不符或账号已撤销 → 0 行受影响 → 409
        result = await db.execute(
            text(
                "UPDATE distribution_platform_account"
                "   SET sync_frequency = :freq, sync_time_of_day = :stod,"
                "       timezone = :tz, revision = revision + 1,"
                "       updated_at = UTC_TIMESTAMP(6)"
                " WHERE tenant_id = :t AND pa_id = :p"
                "   AND revision = :rev AND revoked_at IS NULL"
            ),
            {
                "freq": body.sync_frequency,
                "stod": stod,
                "tz": body.timezone,
                "t": scope.tenant_id,
                "p": pa_id,
                "rev": expected,
            },
        )
        if (result.rowcount or 0) != 1:
            await db.rollback()
            raise ConflictError(message="账号已被修改（revision 不匹配），请刷新后重试")

        fresh = await repo.get(db, tenant_id=scope.tenant_id, pa_id=pa_id)
        await db.commit()

    if fresh is None:
        raise NotFoundError(message="平台账号不存在")
    return _view(fresh)
