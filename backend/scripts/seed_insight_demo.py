#!/usr/bin/env python
"""数据页（P-016）演示指标种子：3 个内容项 × 14 天真实观察记录。

## 为什么要造这批数据

`/data` 页的 KPI、趋势柱、素材表**只能**来自 `IN-04`（`GET /metric-observations`）。
现库里只有 1 条观察（`cnt_e2e_runexec`，2026-12-11，views/likes），
7 根柱和 5 张 KPI 卡全都会是空态——空态是对的，但那验证不了
「有数据分支」的渲染。所以这里补一批**结构完整**的真实行。

## 三条自我约束

1. **走模块自己的仓储**（`MetricObservationRepository.record`），不裸 SQL：
   9 列唯一键、金额/币种成对校验、`data_source` 白名单都由代码保证。
2. **数值是确定性公式，不是随机**：重跑得到同一批数字，便于复现截图对照。
3. **不删任何已有行**：撞上 9 列唯一键就跳过（`find_existing`），
   已有验收数据（例如 `cnt_e2e_runexec` 的那条）原样保留。

## 口径

- 当前窗口 `2026-12-07 .. 2026-12-13`（7 天，页面「近 7 天」用这段）
- 对照窗口 `2026-11-30 .. 2026-12-06`（用于「较上期」涨跌）
- `caliber_version = v1`，`data_source = manual_csv`

用法：

```bash
cd backend
set -a; . ./.env.e2e; set +a
PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_insight_demo.py            # 只打印
PYTHONPATH=src ./.venv/Scripts/python.exe scripts/seed_insight_demo.py --apply    # 真写
```
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sparkrise.common.config.settings import Settings  # noqa: E402
from sparkrise.common.db import build_engine, session_scope  # noqa: E402
from sparkrise.modules.insight.infrastructure.persistence.repositories import (  # noqa: E402
    MetricObservationRepository,
)

TENANT_ID = "e2e-tenant-0001"
WORKSPACE_ID = "e2e-workspace-0001"
LIBRARY_ID = "e2e-library-0001"
BUSINESS_NODE_ID = "e2e-library-0001"
PLATFORM = "douyin"
ACCOUNT_REF = "e2e-douyin-main"
CALIBER = "v1"
BATCH_ID = "seed-insight-demo-20261213"

#: 三个内容项（`POST /plan/content-items` 真建出来的，见交付报告）
CONTENTS: tuple[tuple[str, int], ...] = (
    ("cnt_fb039db80e878dc7f3943916", 4200),  # 冷萃咖啡开箱 · 反问钩子
    ("cnt_ff95c7c2da3a82278695f26e", 3100),  # 办公室冷萃实测 · 真实感
    ("cnt_b1fd7dafbbe42afd2b61c215", 2000),  # 冷萃三小时 · 场景代入
)

PREV_DAYS = tuple(date(2026, 11, 30) + timedelta(days=i) for i in range(7))
CUR_DAYS = tuple(date(2026, 12, 7) + timedelta(days=i) for i in range(7))

#: 逐日系数（确定性，模拟「本周比上周好」与周内波动）
PREV_FACTORS = (0.62, 0.70, 0.68, 0.75, 0.72, 0.80, 0.78)
CUR_FACTORS = (0.82, 0.90, 0.88, 1.05, 1.12, 1.20, 1.26)

#: 比率按**窗口**给不同水平（不是随机抖动）：
#: 上一周互动率更高、完播率更低、ROI 更低——这样「较上期」既有涨也有跌，
#: 页面上的 `.c.up` / `.c.down` 两种走势都能被真实数据覆盖到。
PREV_RATES = {"like": 0.062, "comment": 0.0085, "share": 0.0045, "complete": 0.40, "follow": 0.0021, "roi": 2.05}
CUR_RATES = {"like": 0.052, "comment": 0.0075, "share": 0.0040, "complete": 0.44, "follow": 0.0023, "roi": 2.35}


def build_rows() -> list[dict]:
    """生成 (窗口, 内容, 计数, 金额) 列表。**纯函数**，便于先打印核对。"""
    rows: list[dict] = []
    for days, factors, rates in (
        (PREV_DAYS, PREV_FACTORS, PREV_RATES),
        (CUR_DAYS, CUR_FACTORS, CUR_RATES),
    ):
        for day_index, metric_day in enumerate(days):
            factor = factors[day_index]
            for content_index, (content_id, base) in enumerate(CONTENTS):
                views = int(round(base * factor))
                likes = int(round(views * (rates["like"] - 0.004 * content_index)))
                comments = int(round(views * rates["comment"]))
                shares = int(round(views * rates["share"]))
                completes = int(round(views * (rates["complete"] - 0.02 * content_index)))
                follows = int(round(views * rates["follow"]))
                spend = Decimal(str(round(120 + views * 0.012, 2)))
                revenue = Decimal(
                    str(round(float(spend) * (rates["roi"] + 0.12 * content_index), 2))
                )
                rows.append(
                    {
                        "content_id": content_id,
                        "metric_date": metric_day,
                        "window_start": datetime.combine(metric_day, time(0, 0, 0), tzinfo=UTC),
                        "window_end": datetime.combine(metric_day, time(23, 59, 59), tzinfo=UTC),
                        "counts": {
                            "views": views,
                            "likes": likes,
                            "comments": comments,
                            "shares": shares,
                            "completes": completes,
                            "follows": follows,
                        },
                        "spend": spend,
                        "revenue": revenue,
                        "currency": "CNY",
                    }
                )
    return rows


async def main(apply: bool) -> None:
    rows = build_rows()
    print(f"待写入 {len(rows)} 条（{len(CONTENTS)} 内容 × 14 天）")
    for row in rows[:2] + rows[-2:]:
        print("  样例", row["metric_date"], row["content_id"], row["counts"])

    if not apply:
        print("dry-run：加 --apply 才写库")
        return

    engine = build_engine(Settings())
    repo = MetricObservationRepository()
    created = 0
    skipped = 0
    created_ids: list[str] = []

    async with session_scope(engine) as db:
        for row in rows:
            existing = await repo.find_existing(
                db,
                tenant_id=TENANT_ID,
                content_id=row["content_id"],
                platform=PLATFORM,
                platform_account_ref=ACCOUNT_REF,
                metric_date=row["metric_date"],
                window_start=row["window_start"],
                window_end=row["window_end"],
                data_source="manual_csv",
                caliber_version=CALIBER,
            )
            if existing is not None:
                skipped += 1
                continue
            result = await repo.record(
                db,
                tenant_id=TENANT_ID,
                workspace_id=WORKSPACE_ID,
                library_id=LIBRARY_ID,
                business_node_id=BUSINESS_NODE_ID,
                content_id=row["content_id"],
                platform=PLATFORM,
                platform_account_ref=ACCOUNT_REF,
                data_source="manual_csv",
                metric_date=row["metric_date"],
                window_start=row["window_start"],
                window_end=row["window_end"],
                caliber_version=CALIBER,
                caliber_definition={"caliber_version": CALIBER, "source": "seed_inspect_demo"},
                counts=row["counts"],
                source_batch_id=BATCH_ID,
                source_batch_type="incremental",
                spend=row["spend"],
                revenue=row["revenue"],
                currency=row["currency"],
            )
            created += 1
            created_ids.append(str(result["observation_id"]))
        await db.commit()

    print(f"新建 {created} 条，跳过 {skipped} 条（同 9 列唯一键已存在）")
    for observation_id in created_ids:
        print("  observation_id", observation_id)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true", help="真写库（默认只打印）")
    asyncio.run(main(parser.parse_args().apply))
