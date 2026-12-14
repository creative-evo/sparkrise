"""asset 档案仓储（品牌 / 公司 / 产品 / 头像）。

依据（真实 DDL 反查，2026-12-11）：

| 表 | 主键 | 业务键 | 特点 |
| --- | --- | --- | --- |
| ``asset_brand_profile`` | ``brand_id`` | ``uk (tenant, brand_id)`` | 软删（``deleted_at``） |
| ``asset_company_profile`` | ``node_id`` | 挂 ``business_node`` | **无软删**、无 ``avatar`` 那种指纹 |
| ``asset_product_profile`` | ``node_id`` | 挂 ``business_node`` | 有 ``price_amount DECIMAL(18,6)`` |
| ``asset_avatar`` | ``avatar_id`` | ``params_hash BINARY(32)`` | 参数指纹 + 版权证据 |

## 四个设计要点

### 1. 公司/产品档案的主键是 ``node_id``

这意味着**一个业务节点最多一份档案**。不是「档案表自己有 id」，
而是「档案依附于节点」。好处是查节点详情时直接 JOIN，不需额外映射。

### 2. ``avatar.params_hash`` 是内容指纹

``params`` 变化 → hash 变化。用途：

- 去重（同参数的头像不重复存）
- 缓存失效（hash 变了说明配置变了）
- 审计（能验证「当时用的什么参数」）

### 3. ``avatar.auth_expire`` 是 NOT NULL

**与素材的 ``auth_expire`` 不同**（素材可空）。说明头像**必须有授权期限**——
肖像权是有时效的，不允许「永久授权」。

### 4. ``brand_profile`` 有 ``banned_words``

这是品牌的**负向词表**：生成文案时这些词不能出现。
比「tone_tags」（正向风格）更硬的约束。

## 金额精度

``price_amount DECIMAL(18,6)`` —— 用 ``Decimal`` 不用 ``float``。
浮点会累积舍入误差（0.1 + 0.2 != 0.3），货币计算必须用定点小数。
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

from sparkrise.common.contracts.errors import (
    ConflictError,
    NotFoundError,
    ReasonCode,
    ValidationError,
)
from sparkrise.common.db import ensure_utc, to_db_naive
from sparkrise.common.observability.logging import get_logger, log_extra
from sparkrise.modules.asset.infrastructure.persistence.pagination import (
    clamp_limit,
    cursor_where,
    decode_cursor,
    split_page,
)

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

log = get_logger("asset.profile")

#: 品牌节点的 ``node_type_code``。品牌档案**只能**挂在品牌节点上。
BRAND_NODE_TYPE = "brand"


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


def _json_in(value: Any) -> str:
    """序列化为 JSON 字符串。``None`` → ``[]`` 或 ``{}`` 由调用方决定。"""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _validate_update_keys(
    updates: dict[str, Any] | None, allowed: frozenset[str]
) -> None:
    """``updates`` 的键必须落在白名单内。

    未知列**报错而不是忽略**：静默忽略会让调用方以为自己改成功了一列，实际
    什么都没发生（与「请求里没出现的键保持原值」是两件事）。INSERT 分支也要
    挡——否则未知键在新建路径上被无声吞掉，问题被推迟到第二次写入才暴露。
    """
    if updates is None:
        return
    unknown = set(updates) - allowed
    if unknown:
        raise ValidationError(
            message=f"不支持更新的列: {sorted(unknown)}",
            reason=ReasonCode.VALIDATION_FAILED,
        )


def _set_clause(
    updates: dict[str, Any],
    *,
    allowed: frozenset[str],
    json_defaults: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    """把「要改的列」编成 ``SET`` 片段（不含 ``updated_at``/``revision``）。

    ## 为什么不做「未提供的列保持原值」的合并

    合并需要先读当前行再拼全列，一旦并发就会把别人刚写的值写回去（丢更新）。
    这里只写调用方明确要求的列，其余列根本不进 SET —— 数据库层面就没有覆盖
    的可能。

    ## 列名由调用方保证已过白名单

    列名是**拼进 SQL 的**（不是绑定参数），所以进这里之前必须用
    ``_validate_update_keys`` 挡掉未知列——见各 ``upsert`` 的入口。

    ## ``None`` 的两种含义

    - **JSON 列**是 ``NOT NULL``：``None`` 只能落成空值容器（``[]`` / ``{}``，
      由 ``json_defaults`` 按列给出），不能写 SQL NULL；
    - **文本列**允许 NULL：``None`` 就是显式置空。

    调用方用「键是否出现」表达「要不要改这一列」，用值表达「改成什么」。
    """
    sets: list[str] = []
    params: dict[str, Any] = {}
    for idx, (col, val) in enumerate(updates.items()):
        key = f"u{idx}"
        if col in json_defaults:
            sets.append(f"{col} = CAST(:{key} AS JSON)")
            params[key] = _json_in(val if val is not None else json_defaults[col])
        else:
            sets.append(f"{col} = :{key}")
            params[key] = val
    return ", ".join(sets), params


#: 三种档案各自允许通过 ``updates`` 部分更新的列（白名单，见 ``_set_clause``）
_BRAND_COLUMNS = frozenset(
    {
        "slogan",
        "tone_tags",
        "target_audience",
        "banned_words",
        "brand_colors",
        "font_spec",
        "logo_rules",
        "auth_channels",
        "industry",
    }
)
_COMPANY_COLUMNS = frozenset({"legal_name", "description", "industry", "website"})
_PRODUCT_COLUMNS = frozenset(
    {
        "product_code",
        "description",
        "selling_points",
        "product_views",
        "price_amount",
        "currency",
        "scenes",
        "claims_evidence",
    }
)



#: 三种档案的 JSON 列 → 显式置空时落成的空容器。取值沿用各 upsert 里原来的
#: ``_json_in(x or [])`` / ``_json_in(x or {})``，保证「完整覆盖」路径行为不变。
_BRAND_JSON_DEFAULTS: dict[str, Any] = {
    "tone_tags": [],
    "banned_words": [],
    "brand_colors": [],
    "logo_rules": {},
    "auth_channels": [],
}
_PRODUCT_JSON_DEFAULTS: dict[str, Any] = {
    "selling_points": [],
    "product_views": {},
    "scenes": [],
    "claims_evidence": [],
}



def params_fingerprint(params: dict) -> bytes:
    """头像参数的 SHA256 指纹（``BINARY(32)``）。

    **``sort_keys=True`` 是必须的**：JSON 字典顺序不固定，
    不排序会让相同参数算出不同 hash，失去指纹意义。
    """
    payload = json.dumps(params, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).digest()


class BrandProfileRepository:
    """品牌档案。**有软删除**。"""

    async def upsert(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        brand_id: str,
        slogan: str | None = None,
        tone_tags: list[str] | None = None,
        target_audience: str | None = None,
        banned_words: list[str] | None = None,
        brand_colors: list[dict] | None = None,
        font_spec: str | None = None,
        logo_rules: dict | None = None,
        auth_channels: list[str] | None = None,
        industry: str | None = None,
        updates: dict[str, Any] | None = None,
    ) -> dict:
        """建或更新品牌档案（按 ``brand_id`` 定位）。

        已存在则更新（``revision + 1``），不存在则插入。

        ## ``updates``：只改这些列（部分更新）

        ``None``（默认）＝沿用完整覆盖语义（`AS-02` 的 upsert 走这条：它的 DTO
        要求整份品牌资料）。传 dict 时，UPDATE 的 ``SET`` **只包含 dict 里的
        列**，其余列完全不动 —— 用于 `AS-37` 那种「只改几个字段」的 PATCH。

        键的存在性表达「要不要改」，值表达「改成什么」；键存在且值为 ``None``
        即显式置空（JSON 列是 NOT NULL，故落成 ``[]``／``{}``）。

        ## 先验节点类型再写

        ``brand_id`` 是品牌语义节点的 ``node_id``（DDL 原文），所以写之前必须
        确认那个节点真的是 ``brand`` 类型。少了这一步，库根 / 项目都能被写成
        「品牌」——它们随即出现在品牌列表里，而 ``AS-02`` 详情也照样返回，
        读端无法分辨。这里拦在写路径；读路径由 ``list_by_library`` 过滤、
        ``AS-02`` 比对节点类型，直接写库留下的脏数据也不会流出去。
        """
        if not brand_id:
            raise ValidationError(
                message="brand_id 不能为空", reason=ReasonCode.VALIDATION_FAILED
            )
        if slogan is not None and len(slogan) > 512:
            raise ValidationError(
                message="slogan 超过 512 字符", reason=ReasonCode.VALIDATION_FAILED
            )
        _validate_update_keys(updates, _BRAND_COLUMNS)

        node_type = (
            await session.execute(
                text(
                    """
                    SELECT node_type_code
                      FROM asset_business_node
                     WHERE tenant_id = :t AND library_id = :lib AND node_id = :bid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "lib": library_id, "bid": brand_id},
            )
        ).scalar()
        if node_type is None:
            raise NotFoundError(message="品牌节点不存在")
        if str(node_type) != BRAND_NODE_TYPE:
            raise ValidationError(
                message="品牌档案只能挂在品牌节点上",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        cur = (
            await session.execute(
                text(
                    """
                    SELECT brand_id, revision, deleted_at
                      FROM asset_brand_profile
                     WHERE tenant_id = :t AND brand_id = :bid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "bid": brand_id},
            )
        ).mappings().first()

        now = datetime.now(UTC)
        if cur is not None:
            if cur["deleted_at"] is not None:
                raise ConflictError(message="品牌档案已删除，请先恢复")
            target = updates if updates is not None else {
                "slogan": slogan,
                "tone_tags": tone_tags,
                "target_audience": target_audience,
                "banned_words": banned_words,
                "brand_colors": brand_colors,
                "font_spec": font_spec,
                "logo_rules": logo_rules,
                "auth_channels": auth_channels,
                "industry": industry,
            }
            if not target:
                # 一个列都没要求改：不发空 SET（SQL 语法不合法），直接返回当前版本
                return {
                    "brand_id": brand_id,
                    "revision": int(cur["revision"]),
                    "created": False,
                }
            set_sql, set_params = _set_clause(
                target, allowed=_BRAND_COLUMNS, json_defaults=_BRAND_JSON_DEFAULTS
            )
            await session.execute(
                text(
                    f"""
                    UPDATE asset_brand_profile
                       SET {set_sql},
                           updated_at = :now,
                           revision = revision + 1
                     WHERE tenant_id = :t AND brand_id = :bid
                    """
                ),
                {
                    "t": tenant_id,
                    "bid": brand_id,
                    "now": to_db_naive(now),
                    **set_params,
                },
            )
            rev = int(cur["revision"]) + 1
            created = False
        else:
            await session.execute(
                text(
                    """
                    INSERT INTO asset_brand_profile (
                        tenant_id, workspace_id, library_id, brand_id,
                        slogan, tone_tags, target_audience, banned_words,
                        brand_colors, font_spec, logo_rules, auth_channels,
                        industry, created_at, updated_at, revision, deleted_at
                    ) VALUES (
                        :t, :w, :lib, :bid,
                        :slogan, CAST(:tone AS JSON), :aud, CAST(:banned AS JSON),
                        CAST(:colors AS JSON), :font, CAST(:logo AS JSON),
                        CAST(:channels AS JSON),
                        :industry, :now, :now, 1, NULL
                    )
                    """
                ),
                {
                    "t": tenant_id,
                    "w": workspace_id,
                    "lib": library_id,
                    "bid": brand_id,
                    "slogan": slogan,
                    "tone": _json_in(tone_tags or []),
                    "aud": target_audience,
                    "banned": _json_in(banned_words or []),
                    "colors": _json_in(brand_colors or []),
                    "font": font_spec,
                    "logo": _json_in(logo_rules or {}),
                    "channels": _json_in(auth_channels or []),
                    "industry": industry,
                    "now": to_db_naive(now),
                },
            )
            rev = 1
            created = True

        log.info(
            "品牌档案已写入",
            extra=log_extra(event_name="asset.brand_profile.upserted"),
        )
        return {"brand_id": brand_id, "revision": rev, "created": created}

    async def get(
        self, session: AsyncSession, *, tenant_id: str, brand_id: str
    ) -> dict | None:
        """按 ``brand_id`` 读档案行（**不判节点类型**）。

        档案行是「品牌规则」的存储，节点类型判断留给调用方：`AS-02` 详情要
        对库根/项目返 404，而 `run_executor` 取禁用词只关心档案本身。
        两处口径不同，所以这里不做类型过滤，避免把禁用词读取一并改掉。
        """
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, library_id, brand_id,
                           slogan, tone_tags, target_audience, banned_words,
                           brand_colors, font_spec, logo_rules, auth_channels,
                           industry, created_at, updated_at, revision, deleted_at
                      FROM asset_brand_profile
                     WHERE tenant_id = :t AND brand_id = :bid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "bid": brand_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in ("tone_tags", "banned_words", "brand_colors", "logo_rules", "auth_channels"):
            d[k] = _json_out(d[k])
        d["created_at"] = ensure_utc(d["created_at"])
        d["updated_at"] = ensure_utc(d["updated_at"])
        d["deleted_at"] = ensure_utc(d["deleted_at"])
        return d

    async def soft_delete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        brand_id: str,
        expected_revision: int,
    ) -> None:
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_brand_profile
                   SET deleted_at = :now, updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND brand_id = :bid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            {
                "t": tenant_id,
                "bid": brand_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="品牌档案已被修改或不存在")

    async def list_by_library(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict], str | None]:
        """列本库品牌档案（`AS-01` GET）。

        品牌 = ``node_type_code='brand'`` 的节点 + 本表档案，**两者都要满足**：

        - 只按档案表：库根 / 项目写过档案就成了「品牌」（真实缺陷）
        - 只按节点类型：会列出「节点建了但档案还没写过」的半成品

        ``"<created_at ISO>|<brand_id>"`` 是**不透明游标，前端不得解析或构造，
        只能原样回传**（品牌 ID 是生成值，没有自增列可用）。

        软删的品牌不返回：`AS-03` 退役后档案置 ``deleted_at``，
        再出现在品牌选择器里就是误导。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where("brand_id", decode_cursor(cursor))
        # EXISTS 而不是 JOIN：``where`` 里的 ``created_at``/``brand_id`` 不带表名，
        # JOIN 进来第二张同名表就变成歧义列，子查询不污染外层作用域。
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT tenant_id, workspace_id, library_id, brand_id,
                           slogan, tone_tags, target_audience, banned_words,
                           brand_colors, font_spec, logo_rules, auth_channels,
                           industry, created_at, updated_at, revision, deleted_at
                      FROM asset_brand_profile
                     WHERE tenant_id = :t AND library_id = :lib
                       AND deleted_at IS NULL
                       AND EXISTS (
                            SELECT 1
                              FROM asset_business_node n
                             WHERE n.tenant_id = asset_brand_profile.tenant_id
                               AND n.library_id = asset_brand_profile.library_id
                               AND n.node_id = asset_brand_profile.brand_id
                               AND n.node_type_code = :brand_node_type
                       )
                       {where}
                     ORDER BY created_at DESC, brand_id DESC
                     LIMIT :lim
                    """
                ),
                {
                    "t": tenant_id,
                    "lib": library_id,
                    "lim": limit + 1,
                    "brand_node_type": BRAND_NODE_TYPE,
                    **params,
                },
            )
        ).mappings().all()
        return split_page(
            [_brand_row(r) for r in rows],
            limit,
            id_of=lambda d: str(d["brand_id"]),
            created_of=lambda d: d["created_at"],
        )


class CompanyProfileRepository:
    """公司档案。**主键是 node_id**，无软删除。"""

    async def upsert(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        node_id: str,
        legal_name: str | None = None,
        description: str | None = None,
        industry: str | None = None,
        website: str | None = None,
        updates: dict[str, Any] | None = None,
    ) -> dict:
        """建或更新公司档案（按 ``node_id``）。

        ``website`` 做**基础格式校验**：必须是 http/https 且长度合理。
        不校验域名可解析——那需要网络请求，不该在写路径做。

        ``updates`` 语义同品牌/产品：``None`` ＝完整覆盖；传 dict ＝只改这些列。
        """
        if website:
            if len(website) > 1024:
                raise ValidationError(
                    message="website 超过 1024 字符",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            if not website.startswith(("http://", "https://")):
                raise ValidationError(
                    message="website 必须以 http:// 或 https:// 开头",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
        _validate_update_keys(updates, _COMPANY_COLUMNS)
        if legal_name and len(legal_name) > 255:
            raise ValidationError(
                message="legal_name 超过 255 字符",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        cur = (
            await session.execute(
                text(
                    "SELECT revision FROM asset_company_profile "
                    "WHERE tenant_id = :t AND node_id = :nid LIMIT 1"
                ),
                {"t": tenant_id, "nid": node_id},
            )
        ).scalar()

        now = datetime.now(UTC)
        if cur is not None:
            target = updates if updates is not None else {
                "legal_name": legal_name,
                "description": description,
                "industry": industry,
                "website": website,
            }
            if not target:
                return {"node_id": node_id, "revision": int(cur), "created": False}
            set_sql, set_params = _set_clause(
                target, allowed=_COMPANY_COLUMNS, json_defaults={}
            )
            await session.execute(
                text(
                    f"""
                    UPDATE asset_company_profile
                       SET {set_sql},
                           updated_at = :now, revision = revision + 1
                     WHERE tenant_id = :t AND node_id = :nid AND revision = :rev
                    """
                ),
                {
                    "t": tenant_id,
                    "nid": node_id,
                    "rev": int(cur),
                    "now": to_db_naive(now),
                    **set_params,
                },
            )
            return {"node_id": node_id, "revision": int(cur) + 1, "created": False}

        await session.execute(
            text(
                """
                INSERT INTO asset_company_profile (
                    tenant_id, workspace_id, library_id, node_id,
                    legal_name, description, industry, website,
                    created_at, updated_at, revision
                ) VALUES (
                    :t, :w, :lib, :nid,
                    :ln, :desc, :ind, :web,
                    :now, :now, 1
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "lib": library_id,
                "nid": node_id,
                "ln": legal_name,
                "desc": description,
                "ind": industry,
                "web": website,
                "now": to_db_naive(now),
            },
        )
        return {"node_id": node_id, "revision": 1, "created": True}

    async def get(
        self, session: AsyncSession, *, tenant_id: str, node_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, library_id, node_id,
                           legal_name, description, industry, website,
                           created_at, updated_at, revision
                      FROM asset_company_profile
                     WHERE tenant_id = :t AND node_id = :nid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "nid": node_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["created_at"] = ensure_utc(d["created_at"])
        d["updated_at"] = ensure_utc(d["updated_at"])
        return d


class ProductProfileRepository:
    """产品档案。**主键是 node_id**，有金额字段。"""

    async def upsert(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        node_id: str,
        product_code: str | None = None,
        description: str | None = None,
        selling_points: list | None = None,
        product_views: dict | None = None,
        price_amount: Decimal | None = None,
        currency: str | None = None,
        scenes: list[str] | None = None,
        claims_evidence: list | None = None,
        updates: dict[str, Any] | None = None,
    ) -> dict:
        """建或更新产品档案。

        ## ``updates``：只改这些列（部分更新）

        ``None``（默认）＝完整覆盖语义；传 dict 时 UPDATE 的 ``SET`` **只含
        dict 里的列**，其余列完全不动。键的存在性表达「要不要改」，值表达
        「改成什么」（键存在且值为 ``None`` 即显式置空，JSON 列落成 ``[]``/``{}``）。

        ## 金额与币种必须成对

        ``price_amount`` 与 ``currency`` **要么都有、要么都没有**。
        只有金额没有币种无法解释；只有币种没有金额没意义。

        ## 币种格式

        ``CHAR(3)`` —— ISO 4217 三位代码（USD/CNY/EUR）。
        **大写规范化**，不接受 ``usd``。
        """
        if (price_amount is None) != (currency is None):
            raise ValidationError(
                message="price_amount 与 currency 必须成对提供",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if currency is not None:
            cur_norm = currency.strip().upper()
            if len(cur_norm) != 3 or not cur_norm.isalpha():
                raise ValidationError(
                    message="currency 必须是 3 位 ISO 4217 代码",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            currency = cur_norm
        if price_amount is not None and price_amount < 0:
            raise ValidationError(
                message="price_amount 不能为负",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if product_code and len(product_code) > 128:
            raise ValidationError(
                message="product_code 超过 128 字符",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        _validate_update_keys(updates, _PRODUCT_COLUMNS)

        cur = (
            await session.execute(
                text(
                    "SELECT revision FROM asset_product_profile "
                    "WHERE tenant_id = :t AND node_id = :nid LIMIT 1"
                ),
                {"t": tenant_id, "nid": node_id},
            )
        ).scalar()

        if updates is not None:
            # 部分更新时上面那段校验作用在 kwargs 上（多为 None），所以要在
            # ``updates`` 上再走一遍：币种规范化 + 非负。幅值上限由路由层拦。
            if updates.get("currency") is not None:
                cur_norm = str(updates["currency"]).strip().upper()
                if len(cur_norm) != 3 or not cur_norm.isalpha():
                    raise ValidationError(
                        message="currency 必须是 3 位 ISO 4217 代码",
                        reason=ReasonCode.VALIDATION_FAILED,
                    )
                updates = {**updates, "currency": cur_norm}
            amount = updates.get("price_amount")
            if amount is not None and amount < 0:
                raise ValidationError(
                    message="price_amount 不能为负",
                    reason=ReasonCode.VALIDATION_FAILED,
                )

        now = datetime.now(UTC)
        params = {
            "t": tenant_id,
            "w": workspace_id,
            "lib": library_id,
            "nid": node_id,
            "code": product_code,
            "desc": description,
            "sp": _json_in(selling_points or []),
            "views": _json_in(product_views or {}),
            "price": price_amount,
            "cur": currency,
            "scenes": _json_in(scenes or []),
            "claims": _json_in(claims_evidence or []),
            "now": to_db_naive(now),
        }

        if cur is not None:
            target = updates if updates is not None else {
                "product_code": product_code,
                "description": description,
                "selling_points": selling_points,
                "product_views": product_views,
                "price_amount": price_amount,
                "currency": currency,
                "scenes": scenes,
                "claims_evidence": claims_evidence,
            }
            if not target:
                return {
                    "node_id": node_id,
                    "revision": int(cur),
                    "created": False,
                }
            set_sql, set_params = _set_clause(
                target, allowed=_PRODUCT_COLUMNS, json_defaults=_PRODUCT_JSON_DEFAULTS
            )
            await session.execute(
                text(
                    f"""
                    UPDATE asset_product_profile
                       SET {set_sql},
                           updated_at = :now, revision = revision + 1
                     WHERE tenant_id = :t AND node_id = :nid AND revision = :rev
                    """
                ),
                {
                    "t": tenant_id,
                    "nid": node_id,
                    "rev": int(cur),
                    "now": to_db_naive(now),
                    **set_params,
                },
            )
            return {"node_id": node_id, "revision": int(cur) + 1, "created": False}

        await session.execute(
            text(
                """
                INSERT INTO asset_product_profile (
                    tenant_id, workspace_id, library_id, node_id,
                    product_code, description, selling_points, product_views,
                    price_amount, currency, scenes, claims_evidence,
                    created_at, updated_at, revision
                ) VALUES (
                    :t, :w, :lib, :nid,
                    :code, :desc, CAST(:sp AS JSON), CAST(:views AS JSON),
                    :price, :cur, CAST(:scenes AS JSON), CAST(:claims AS JSON),
                    :now, :now, 1
                )
                """
            ),
            params,
        )
        return {"node_id": node_id, "revision": 1, "created": True}

    async def get(
        self, session: AsyncSession, *, tenant_id: str, node_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, library_id, node_id,
                           product_code, description, selling_points, product_views,
                           price_amount, currency, scenes, claims_evidence,
                           created_at, updated_at, revision
                      FROM asset_product_profile
                     WHERE tenant_id = :t AND node_id = :nid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "nid": node_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        for k in ("selling_points", "product_views", "scenes", "claims_evidence"):
            d[k] = _json_out(d[k])
        # DECIMAL 保持 Decimal，**不转 float**（避免精度损失）
        d["created_at"] = ensure_utc(d["created_at"])
        d["updated_at"] = ensure_utc(d["updated_at"])
        return d


class AvatarRepository:
    """数字人头像档案。``params_hash`` 是内容指纹。"""

    async def create(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        workspace_id: str,
        library_id: str,
        business_node_id: str,
        avatar_name: str,
        params: dict,
        auth_expire: datetime,
        channels: list[str] | None = None,
        copyright: str | None = None,
        params_schema_version: str = "v1",
        rights_status: str = "unknown",
        license_evidence_object_id: str | None = None,
    ) -> dict:
        """建头像档案。

        ## ``auth_expire`` 必须显式给

        与素材不同（素材的 ``auth_expire`` 可空），头像**必须有授权期限**。
        原因：肖像权有时效，不允许"永��授权"的头像记录。

        ## ``params_hash`` 自动计算

        由 ``params`` 内容决定（``sort_keys`` 保证稳定性）。
        """
        if not avatar_name.strip() or len(avatar_name) > 255:
            raise ValidationError(
                message="avatar_name 非法", reason=ReasonCode.VALIDATION_FAILED
            )
        if auth_expire.tzinfo is None:
            raise ValidationError(
                message="auth_expire 必须带时区（UTC）",
                reason=ReasonCode.VALIDATION_FAILED,
            )
        if params_hash_dup := await self._find_by_hash(
            session,
            tenant_id=tenant_id,
            library_id=library_id,
            params_hash=params_fingerprint(params),
            business_node_id=business_node_id,
        ):
            # 同参数已存在：返回已有的，**不重复建**
            log.info(
                "头像参数重复，复用已有记录",
                extra=log_extra(event_name="asset.avatar.reused"),
            )
            return {"avatar_id": params_hash_dup, "reused": True}

        aid = _new_id("ava")
        now = datetime.now(UTC)
        await session.execute(
            text(
                """
                INSERT INTO asset_avatar (
                    tenant_id, workspace_id, avatar_id, library_id,
                    avatar_name, params, auth_expire, channels,
                    copyright, status, created_at, updated_at, revision,
                    params_schema_version, params_hash, rights_status,
                    license_evidence_object_id, deleted_at, business_node_id
                ) VALUES (
                    :t, :w, :aid, :lib,
                    :name, CAST(:params AS JSON), :exp, CAST(:channels AS JSON),
                    :cr, 'enabled', :now, :now, 1,
                    :schema_ver, :hash, :rights,
                    :evidence, NULL, :node
                )
                """
            ),
            {
                "t": tenant_id,
                "w": workspace_id,
                "aid": aid,
                "lib": library_id,
                "name": avatar_name,
                "params": _json_in(params),
                "exp": to_db_naive(auth_expire),
                "channels": _json_in(channels or []),
                "cr": copyright,
                "now": to_db_naive(now),
                "schema_ver": params_schema_version,
                "hash": params_fingerprint(params),
                "rights": rights_status,
                "evidence": license_evidence_object_id,
                "node": business_node_id,
            },
        )
        return {"avatar_id": aid, "reused": False}

    async def _find_by_hash(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        params_hash: bytes,
        business_node_id: str,
    ) -> str | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT avatar_id FROM asset_avatar
                     WHERE tenant_id = :t AND library_id = :lib
                       AND params_hash = :h AND business_node_id = :node
                       AND deleted_at IS NULL
                     LIMIT 1
                    """
                ),
                {
                    "t": tenant_id,
                    "lib": library_id,
                    "h": params_hash,
                    "node": business_node_id,
                },
            )
        ).scalar()
        return str(row) if row else None

    async def get(
        self, session: AsyncSession, *, tenant_id: str, avatar_id: str
    ) -> dict | None:
        row = (
            await session.execute(
                text(
                    """
                    SELECT tenant_id, workspace_id, avatar_id, library_id,
                           avatar_name, params, auth_expire, channels,
                           copyright, status, created_at, updated_at, revision,
                           params_schema_version, params_hash, rights_status,
                           license_evidence_object_id, deleted_at, business_node_id
                      FROM asset_avatar
                     WHERE tenant_id = :t AND avatar_id = :aid
                     LIMIT 1
                    """
                ),
                {"t": tenant_id, "aid": avatar_id},
            )
        ).mappings().first()
        if not row:
            return None
        d = dict(row)
        d["params"] = _json_out(d["params"])
        d["channels"] = _json_out(d["channels"])
        d["params_hash"] = bytes(d["params_hash"]).hex() if d["params_hash"] else None
        for k in ("auth_expire", "created_at", "updated_at", "deleted_at"):
            d[k] = ensure_utc(d[k])
        return d

    async def list_expiring(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        within_days: int = 30,
        limit: int = 100,
    ) -> list[dict]:
        """列即将到期的头像（授权管理用）。

        `26` 的 ``auth_expire`` 设计意图就是做**到期提醒**——
        肖像权过期后继续使用会有法律风险。
        """
        rows = (
            await session.execute(
                text(
                    """
                    SELECT avatar_id, avatar_name, auth_expire, rights_status
                      FROM asset_avatar
                     WHERE tenant_id = :t AND deleted_at IS NULL
                       AND auth_expire <= DATE_ADD(UTC_TIMESTAMP(6), INTERVAL :d DAY)
                     ORDER BY auth_expire
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "d": within_days, "lim": limit},
            )
        ).mappings().all()
        return [
            {**dict(r), "auth_expire": ensure_utc(r["auth_expire"])} for r in rows
        ]

    async def soft_delete(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        avatar_id: str,
        expected_revision: int,
    ) -> None:
        now = datetime.now(UTC)
        result = await session.execute(
            text(
                """
                UPDATE asset_avatar
                   SET deleted_at = :now, status = 'deleted',
                       updated_at = :now, revision = revision + 1
                 WHERE tenant_id = :t AND avatar_id = :aid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            {
                "t": tenant_id,
                "aid": avatar_id,
                "rev": expected_revision,
                "now": to_db_naive(now),
            },
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="头像档案已被修改或不存在")

    async def list_by_library(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        library_id: str,
        within_days: int | None = None,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict], str | None]:
        """列本库头像（`AS-19` GET）。

        ``within_days`` 非空时只返回「该天数内到期」的头像——授权管理页要的
        就是这批：肖像权过期后继续使用有法律风险，临期清单比全量清单有用。

        ## 游标

        ``"<created_at ISO>|<avatar_id>"`` 是**不透明游标，前端不得解析或构造，
        只能原样回传**。带 ``within_days`` 过滤时仍按 ``created_at`` 定位，
        过滤条件本身不变，翻页不会漏行。
        """
        limit = clamp_limit(limit)
        where, params = cursor_where("avatar_id", decode_cursor(cursor))
        expiring = ""
        if within_days is not None:
            expiring = (
                "AND auth_expire <= DATE_ADD(UTC_TIMESTAMP(6), INTERVAL :days DAY)"
            )
            params["days"] = int(within_days)
        rows = (
            await session.execute(
                text(
                    f"""
                    SELECT tenant_id, workspace_id, avatar_id, library_id,
                           avatar_name, params, auth_expire, channels,
                           copyright, status, created_at, updated_at, revision,
                           params_schema_version, params_hash, rights_status,
                           license_evidence_object_id, deleted_at, business_node_id
                      FROM asset_avatar
                     WHERE tenant_id = :t AND library_id = :lib
                       AND deleted_at IS NULL
                       {expiring}
                       {where}
                     ORDER BY created_at DESC, avatar_id DESC
                     LIMIT :lim
                    """
                ),
                {"t": tenant_id, "lib": library_id, "lim": limit + 1, **params},
            )
        ).mappings().all()
        return split_page(
            [_avatar_row(r) for r in rows],
            limit,
            id_of=lambda d: str(d["avatar_id"]),
            created_of=lambda d: d["created_at"],
        )

    #: `AS-19` PATCH 允许原地改的列。``params_schema_version`` 不在其中：
    #: 改 schema 版本等于换一种解释方式，已消费的参数快照会跟着变义。
    _PATCH_COLUMNS = frozenset({"avatar_name", "params", "auth_expire", "channels"})

    async def update_params(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        avatar_id: str,
        expected_revision: int,
        fields: dict[str, Any],
    ) -> None:
        """改头像参数 / 授权期限（`AS-19` PATCH）。

        ## 为什么不走 ``create``

        ``create`` 按 ``params_hash`` 复用或**新建**一条档案。PATCH 若走它，
        改一次参数就会多出一条头像记录，历史产物里那份参数快照与
        ``avatar_id`` 的对应关系随之断开。所以只能原地 ``UPDATE``。

        ## ``params`` 变了必须重算 ``params_hash``

        指纹是「同库同节点同参数不重复建」的去重键。只改 ``params`` 不重算 hash，
        下一次 POST 就会用旧指纹查不到这行，再建一条一模一样的档案。
        重算后还要查一次重名：撞上了给 409，而不是等唯一键抛 500。

        ## ``auth_expire`` 是 NOT NULL 且必须带时区

        传 ``None`` 等于「去掉授权期限」，与 DDL 和 `AS-19` 的设计意图冲突
        （肖像权不允许永久授权），直接 400。
        """
        if not fields:
            raise ValidationError(
                message="没有要更新的字段", reason=ReasonCode.VALIDATION_FAILED
            )
        unknown = set(fields) - self._PATCH_COLUMNS
        if unknown:
            raise ValidationError(
                message=f"不允许更新的列 {sorted(unknown)}",
                reason=ReasonCode.VALIDATION_FAILED,
            )

        current = await self.get(session, tenant_id=tenant_id, avatar_id=avatar_id)
        if current is None or current["deleted_at"] is not None:
            raise NotFoundError(message="头像档案不存在")

        new_hash: bytes | None = None
        if "params" in fields:
            new_params = fields["params"] or {}
            if not isinstance(new_params, dict):
                raise ValidationError(
                    message="params 必须是对象", reason=ReasonCode.VALIDATION_FAILED
                )
            new_hash = params_fingerprint(new_params)
            dup = await self._find_by_hash(
                session,
                tenant_id=tenant_id,
                library_id=str(current["library_id"]),
                params_hash=new_hash,
                business_node_id=str(current["business_node_id"]),
            )
            if dup is not None and dup != avatar_id:
                raise ConflictError(message="同库同节点已有相同参数的头像档案")

        if "auth_expire" in fields:
            expire = fields["auth_expire"]
            if expire is None:
                raise ValidationError(
                    message="auth_expire 不能清空（头像必须有授权期限）",
                    reason=ReasonCode.VALIDATION_FAILED,
                )
            if not isinstance(expire, datetime) or expire.tzinfo is None:
                raise ValidationError(
                    message="auth_expire 必须带时区（UTC）",
                    reason=ReasonCode.VALIDATION_FAILED,
                )

        if "avatar_name" in fields:
            name = fields["avatar_name"]
            if not isinstance(name, str) or not name.strip() or len(name) > 255:
                raise ValidationError(
                    message="avatar_name 非法", reason=ReasonCode.VALIDATION_FAILED
                )

        assignments: list[str] = []
        params: dict[str, Any] = {
            "t": tenant_id,
            "aid": avatar_id,
            "rev": expected_revision,
            "now": to_db_naive(datetime.now(UTC)),
        }
        for idx, (column, value) in enumerate(fields.items()):
            holder = f"v{idx}"
            if column == "params":
                # ``params`` 是 ``JSON NOT NULL``：清空只能写 {}，不能写 NULL
                assignments.append(f"params = CAST(:{holder} AS JSON)")
                assignments.append("params_hash = :new_hash")
                params[holder] = _json_in(value or {})
                params["new_hash"] = new_hash
            elif column == "channels":
                assignments.append(f"channels = CAST(:{holder} AS JSON)")
                params[holder] = _json_in(value or [])
            elif column == "auth_expire":
                assignments.append(f"auth_expire = :{holder}")
                params[holder] = to_db_naive(value)
            else:
                assignments.append(f"{column} = :{holder}")
                params[holder] = value

        result = await session.execute(
            text(
                f"""
                UPDATE asset_avatar
                   SET {", ".join(assignments)},
                       updated_at = :now,
                       revision = revision + 1
                 WHERE tenant_id = :t AND avatar_id = :aid
                   AND revision = :rev AND deleted_at IS NULL
                """
            ),
            params,
        )
        if (result.rowcount or 0) != 1:
            raise ConflictError(message="头像档案已被修改，请刷新后重试")


def _brand_row(row) -> dict:  # type: ignore[no-untyped-def]
    """品牌档案行 → 字典（JSON 列与时间列就地归一）。"""
    d = dict(row)
    for key in (
        "tone_tags",
        "banned_words",
        "brand_colors",
        "logo_rules",
        "auth_channels",
    ):
        d[key] = _json_out(d[key])
    for key in ("created_at", "updated_at", "deleted_at"):
        d[key] = ensure_utc(d[key])
    return d


def _avatar_row(row) -> dict:  # type: ignore[no-untyped-def]
    """头像行 → 字典。``params_hash`` 是 ``BINARY(32)``，出参统一 hex。"""
    d = dict(row)
    d["params"] = _json_out(d["params"])
    d["channels"] = _json_out(d["channels"])
    d["params_hash"] = bytes(d["params_hash"]).hex() if d["params_hash"] else None
    for key in ("auth_expire", "created_at", "updated_at", "deleted_at"):
        d[key] = ensure_utc(d[key])
    return d
