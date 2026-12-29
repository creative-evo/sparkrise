"""把 13 个队列的业务处理器装配到 ``runtime.tasks`` 的注册表。

## 为什么装配放在 runtime、实现在模块

`AGENTS.md` 的依赖方向是 **runtime 不依赖业务模块**。但 Celery 必须知道
「哪个任务名对应哪个函数」。所以拆成两半：

| 位置 | 内容 |
| --- | --- |
| ``modules/<m>/application/tasks.py`` | 处理器实现（只依赖本模块仓储 + ``common/``） |
| 本文件 | 任务名 → 处理器的**静态映射**（唯一知道全部模块的地方） |

与 ``runtime/scan_ports.build_ports`` 同一个套路：control 只认 Protocol，
装配由这一层完成。改动这里只影响"接线"，不影响业务。

## 13 个队列 → 处理器

| 队列任务名 | 处理器 | 能真改库 |
| --- | --- | --- |
| ``sr.asset.parse.media`` | ``handle_parse`` | ✅（带 text 时） |
| ``sr.asset.index.batch`` | ``handle_index`` | ✅ |
| ``sr.plan.plan.batch`` | ``handle_plan`` | ✅（带 result 时） |
| ``sr.production.generation.batch`` | ``handle_generation`` | ✅（带 progress 时） |
| ``sr.production.render.media`` | ``handle_render`` | ✅（带 progress 时） |
| ``sr.distribution.publish.integration`` | ``handle_publish`` | ✅（带 outcome 时） |
| ``sr.insight.sync.integration`` | ``handle_sync`` | ✅（带 rows 时） |
| ``sr.insight.import.media`` | ``handle_import`` | ✅（带 rows 时） |
| ``sr.insight.report.batch`` | ``handle_report`` | ✅（带 result 时） |
| ``sr.viral.viral.batch`` | ``handle_viral`` | ✅（带 result 时） |
| ``sr.conversation.turn.interactive`` | ``handle_turn`` | ✅（带 status/message 时） |
| ``sr.ai.provider.interactive`` | ``handle_provider_interactive`` | ✅（带 outcome 时） |
| ``sr.ai.provider.batch`` | ``handle_provider_batch`` | ✅（带 outcome 时） |
| ``ai.call.finished``（非队列任务，宿主 ``ai.provider.batch``） | ``handle_call_finished`` | ✅（写收据） |

"能真改库"的意思：**不依赖任何外部服务就能改数据库状态**。
括号里是 sidestep——payload 里带结果就等价于上游已算好；
不带则走外部端口，端口没注册就显式失败（不写假数据）。
"""

from __future__ import annotations

import importlib
from typing import Any

from sparkrise.common.observability.logging import get_logger, log_extra

log = get_logger("runtime.task_handlers")

#: ``任务名 → (模块路径, 函数名)``。唯一知道全部模块的地方。
HANDLER_MAP: dict[str, tuple[str, str]] = {
    "sr.asset.parse.media": (
        "sparkrise.modules.asset.application.tasks",
        "handle_parse",
    ),
    "sr.asset.index.batch": (
        "sparkrise.modules.asset.application.tasks",
        "handle_index",
    ),
    "sr.plan.plan.batch": (
        "sparkrise.modules.plan.application.tasks",
        "handle_plan",
    ),
    "sr.production.generation.batch": (
        "sparkrise.modules.production.application.tasks",
        "handle_generation",
    ),
    "sr.production.render.media": (
        "sparkrise.modules.production.application.tasks",
        "handle_render",
    ),
    "sr.distribution.publish.integration": (
        "sparkrise.modules.distribution.application.tasks",
        "handle_publish",
    ),
    "sr.insight.sync.integration": (
        "sparkrise.modules.insight.application.tasks",
        "handle_sync",
    ),
    "sr.insight.import.media": (
        "sparkrise.modules.insight.application.tasks",
        "handle_import",
    ),
    "sr.insight.report.batch": (
        "sparkrise.modules.insight.application.tasks",
        "handle_report",
    ),
    "sr.viral.viral.batch": (
        "sparkrise.modules.viral.application.tasks",
        "handle_viral",
    ),
    "sr.conversation.turn.interactive": (
        "sparkrise.modules.conversation.application.tasks",
        "handle_turn",
    ),
    "sr.ai.provider.interactive": (
        "sparkrise.modules.ai.application.tasks",
        "handle_provider_interactive",
    ),
    "sr.ai.provider.batch": (
        "sparkrise.modules.ai.application.tasks",
        "handle_provider_batch",
    ),
    # ai 的下行通知：不是 13 个队列任务名之一，复用 ai.provider.batch 队列
    # （见 runtime/celery_app.EXTRA_TASK_SPECS）。以前它没人消费 → 消息被丢弃。
    "ai.call.finished": (
        "sparkrise.modules.ai.application.finished_handler",
        "handle_call_finished",
    ),
    # run 派发（03 §3.1：queued 必须被领走）。7 个模块共用一个实现：
    # 领租约 + 记 attempt + 写 RunStateChanged，再交给该 run_type 的执行器。
    "sr.run.dispatch.asset": ("sparkrise.common.run_dispatch", "handle_run_dispatch"),
    "sr.run.dispatch.plan": ("sparkrise.common.run_dispatch", "handle_run_dispatch"),
    "sr.run.dispatch.production": (
        "sparkrise.common.run_dispatch",
        "handle_run_dispatch",
    ),
    "sr.run.dispatch.distribution": (
        "sparkrise.common.run_dispatch",
        "handle_run_dispatch",
    ),
    "sr.run.dispatch.insight": ("sparkrise.common.run_dispatch", "handle_run_dispatch"),
    "sr.run.dispatch.viral": ("sparkrise.common.run_dispatch", "handle_run_dispatch"),
    "sr.run.dispatch.conversation": (
        "sparkrise.common.run_dispatch",
        "handle_run_dispatch",
    ),
    # 导出命令（`PL-08`）：信封里带 run_id，处理动作与 run 派发完全相同
    # （领租约 → 交给该 run_type 的执行器）。所以直接复用 ``handle_run_dispatch``，
    # 不另写一个只做转发的壳——两个触发点（run 进 queued 的派发事件、导出命令事件）
    # 靠 ``acquire_lease`` 的 CAS 互斥，第二个必然拿到 ``not_claimable``。
    "sr.plan.export": ("sparkrise.common.run_dispatch", "handle_run_dispatch"),
    # 市场查询（CHG-013，IN-09）：宿主 insight.sync.integration（非队列任务名）
    "sr.insight.market_query.integration": (
        "sparkrise.modules.insight.application.market.tasks",
        "handle_market_query",
    ),
    # 品牌异步同步到 BrandVault（66 §1.2，GAP-01）：宿主 asset 主队列（非队列任务名）
    "sr.asset.brand.sync": (
        "sparkrise.modules.asset.application.brand_sync_task",
        "handle_brand_sync",
    ),
    # 对象 GC（66 §17.3）：宿主 asset 主队列（非队列任务名）
    "sr.asset.cleanup.media": (
        "sparkrise.modules.asset.application.cleanup",
        "handle_cleanup_media",
    ),
    # 对象迁移 M3（66 §19）：旧驱动 → OSS 逐对象搬迁
    "sr.asset.migrate.objects": (
        "sparkrise.modules.asset.application.migration",
        "handle_migrate_objects",
    ),
}

#: ``(module, run_type) → 执行器``（run 领到之后到底做什么）。
#:
#: 与 :data:`HANDLER_MAP` 同一套路：**runtime 是唯一知道全部模块的地方**，
#: 具体实现留在模块里。没有登记执行器的 run_type 不会被假装执行
#: （``common/run_dispatch.handle_run_dispatch`` 会打 WARNING 并保留打开的 attempt）。
RUN_EXECUTOR_MAP: dict[tuple[str, str], tuple[str, str]] = {
    # ---- production ----
    ("production", "production.generate"): (
        "sparkrise.modules.production.application.run_executor",
        "execute_generation_run",
    ),
    ("production", "production.render"): (
        "sparkrise.modules.production.application.run_executor",
        "execute_render_run",
    ),
    # viral 交接建的是同一个 ``production_generate_task``，只是来源不同
    ("production", "production.viral_handoff"): (
        "sparkrise.modules.production.application.run_executor",
        "execute_viral_handoff_run",
    ),
    # W4（66 §13.1 / BUG-07）：PR-06 确认渲染 → 实际渲染的唯一交接。
    # 按 edit_id 取 task_id 走 handle_render（CAP_PRODUCTION_RENDER 端口：
    # 配了 brandvault 即 BrandvaultRenderAdapter）。
    ("production", "production.render_confirm"): (
        "sparkrise.modules.production.application.run_executor",
        "execute_render_confirm_run",
    ),
    # ---- plan ----
    ("plan", "plan.generate"): (
        "sparkrise.modules.plan.application.run_executor",
        "execute_plan_generate_run",
    ),
    # 导出：以前显式延后（「产物归 asset 域，本仓没有 asset 侧消费器」）。
    # 现在导出动作落在 plan 的执行器里（渲染字节），登记仍走 asset 的
    # ``ExportRecordPort``——归属边界没变，只是把缺的那一段补上。
    ("plan", "plan.export"): (
        "sparkrise.modules.plan.application.run_executor",
        "execute_export_run",
    ),
    # ---- insight ----
    ("insight", "metric_import"): (
        "sparkrise.modules.insight.application.run_executor",
        "execute_metric_import_run",
    ),
    ("insight", "metric_sync"): (
        "sparkrise.modules.insight.application.run_executor",
        "execute_metric_sync_run",
    ),
    ("insight", "insight_report"): (
        "sparkrise.modules.insight.application.run_executor",
        "execute_insight_report_run",
    ),
    # C6：应用建议的落地动作仍归 plan（apply_suggestion），但 run 由 insight
    # 自己的执行器收敛：经 worker 端口调 plan，收到回执才置 applied / 收尾。
    ("insight", "insight.suggestion.apply"): (
        "sparkrise.modules.insight.application.run_executor",
        "execute_suggestion_apply_run",
    ),
    # ---- asset ----
    ("asset", "asset.upload_verify"): (
        "sparkrise.modules.asset.application.upload_verify",
        "execute_upload_verify",
    ),
    ("asset", "asset.parse"): (
        "sparkrise.modules.asset.application.run_executor",
        "execute_asset_parse_run",
    ),
    # 合规 runner 与 parse 共用 asset 队列（13 队列固定，不新开 Celery 队列）；
    # 纯文本/timeline 无 parse_task，走 compliance_input 快照支路。
    ("asset", "asset.compliance"): (
        "sparkrise.modules.asset.application.run_executor",
        "execute_asset_compliance_run",
    ),
    # AS-28 落地（W4）：导出 → 读成品 → 渲染素材包 → 落对象存储 → 登记完成。
    # 只在 asset 域内（读成品、渲染、complete_export），无跨模块依赖。
    ("asset", "asset.export"): (
        "sparkrise.modules.asset.application.run_executor",
        "execute_asset_export_run",
    ),
    # ---- distribution ----
    ("distribution", "publish"): (
        "sparkrise.modules.distribution.application.run_executor",
        "execute_publish_run",
    ),
    # DS-06 落地（W4）：人工导出 → 渲染素材包 → 落对象存储 → asset 登记完成。
    # 归属边界不变：渲染在 distribution 执行器，登记走 asset 的 ExportRecordPort。
    ("distribution", "distribution.export"): (
        "sparkrise.modules.distribution.application.run_executor",
        "execute_export_run",
    ),
    # ---- viral ----
    # VR-01 受理时建真实 run（viral_analyze）：取可读文本 → handle_viral 回写结构；
    # 缺文本/端口未配置显式失败，不写假结构。
    ("viral", "viral_analyze"): (
        "sparkrise.modules.viral.application.run_executor",
        "execute_viral_analyze_run",
    ),
}

#: **故意不登记执行器**的 run_type（每条都必须在 ``tests/unit/test_run_executors.py``
#: 里出现，且测试会断言它们真的没有登记）。
#:
#: 共同特征：路由建了 run，但**动作归另一个域**或**本仓还没有对应处理器**。
#: 给它们写空执行器＝把空转从 ``running`` 挪到 ``succeeded``，前端会显示
#: 任务已完成而实际什么也没发生，所以宁可让 ``run.dispatch.no_executor``
#: 的 WARNING 把缺口暴露出来（运维可 grep），等真正的处理器落地再登记。
RUN_EXECUTOR_DEFERRED: dict[tuple[str, str], str] = {
    ("production", "production.regen_shot"): (
        "PR-07 只建 run + production_regen_shot 行；本仓没有镜头重生成的处理器"
    ),
    ("production", "production.audio_generate"): (
        "PR-08 只建 run；本仓没有音频重生成（TTS/BGM）的处理器"
    ),
}


def install_handlers() -> list[str]:
    """导入并按映射注册处理器。返回已装配的任务名（排序）。

    导入失败**不吞**：少一个模块说明代码或依赖坏了，
    静默跳过会让那个队列在生产里变成"永远未注册"，排查成本极高。

    同时装配 run 执行器（:data:`RUN_EXECUTOR_MAP`）：没有执行器时 run 只能
    被领取、不能被推进，那等于把「空转」从 queued 挪到 running。
    """
    from sparkrise.common.run_dispatch import register_run_executor
    from sparkrise.runtime import tasks as runtime_tasks

    installed: list[str] = []
    for task_name, (module_path, attr) in HANDLER_MAP.items():
        module = importlib.import_module(module_path)
        handler: Any = getattr(module, attr)
        runtime_tasks.register_handler(task_name, handler)
        installed.append(task_name)

    for (owner, run_type), (module_path, attr) in RUN_EXECUTOR_MAP.items():
        module = importlib.import_module(module_path)
        register_run_executor(owner, run_type, getattr(module, attr))

    log.info(
        "任务处理器已装配",
        extra=log_extra(
            event_name="runtime.handlers.installed",
            safe_reason=str(len(installed)),
        ),
    )
    return sorted(installed)


__all__ = [
    "HANDLER_MAP",
    "RUN_EXECUTOR_DEFERRED",
    "RUN_EXECUTOR_MAP",
    "install_handlers",
]
