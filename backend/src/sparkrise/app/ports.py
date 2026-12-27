"""跨模块 typed port 的装配点（web 进程里唯一 ``new`` 适配器的地方）。

## 为什么装配住在这里

`AGENTS.md` 的依赖方向：**模块之间只认 ``application/ports`` 的 Protocol**，
具体适配器由「装配层」构造。`runtime/` 只许认 Protocol（它有架构测试
``TestRuntimeIndependence``），所以把「Protocol → 适配器」的绑定放在
``app/``：web 进程启动装配、路由按需取用。

好处是路由里**不出现** ``AccountPointsPort(...)`` 这类构造——换实现只改
本文件，不改业务代码。

## web 与 worker 都要用它

- **web**：``app/lifespan.py`` 启动时 ``build_ports(engine)`` → ``app.state.sr.ports``
- **worker**：启动时必须 ``runtime.tasks.set_ports_factory(build_ports)``，
  否则生成任务成功后拿不到点数端口，结算会**显式失败**（503）而不是静默少收钱。
  注意 ``bridge.set_engine_factory`` 目前同样没有在仓内调用——两者都属于
  *部署侧 bootstrap* 的职责，缺失时表现为「有 DB 的任务拒绝执行」，
  而不是伪造结果。

## 为什么是一个只读 dataclass

``Ports`` 是进程级单例集合，构造完不再变。用 ``frozen`` 而不是 dict，
让「拼错 key」在 import 期就暴露（``ports.point`` → AttributeError），
而不是运行期拿到 ``None`` 再静默跳过——静默跳过正是
「点数预约空转」那类缺陷的土壤。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Mapping
from sparkrise.common.contracts.observations import ObservationPort

from sparkrise.modules.account.infrastructure.adapters.authorization_port import (
    AccountAuthorizationAdapter,
)
from sparkrise.modules.account.infrastructure.adapters.points_port import (
    AccountPointsPort,
)
from sparkrise.modules.account.infrastructure.adapters.pricing_port import (
    AccountPricingPort,
)
from sparkrise.modules.asset.infrastructure.adapters.brand_rule_port import (
    AssetBrandRulePort,
)
from sparkrise.modules.asset.infrastructure.adapters.node_subtree_port import (
    AssetNodeSubtreePort,
)
from sparkrise.modules.plan.infrastructure.adapters.workbench_counter import (
    PlanPendingConfirmationCounter,
)
from sparkrise.modules.production.infrastructure.adapters.workbench_counter import (
    ProductionGeneratingTaskCounter,
)
from sparkrise.modules.distribution.infrastructure.adapters.workbench_counter import (
    DistributionPendingPublishCounter,
)
from sparkrise.modules.insight.infrastructure.adapters.workbench_counter import (
    InsightReportCounter,
)
from sparkrise.modules.plan.infrastructure.adapters.suggestion_apply import (
    PlanSuggestionApplyAdapter,
)
from sparkrise.modules.ai.infrastructure.adapters.model_catalog import (
    AiModelCatalogAdapter,
)
from sparkrise.modules.asset.infrastructure.adapters.business_node_lookup import (
    AssetBusinessNodeLookupAdapter,
)
from sparkrise.modules.asset.infrastructure.adapters.export_records import (
    AssetExportRecordAdapter,
)
from sparkrise.modules.asset.infrastructure.adapters.render_media import (
    AssetRenderMediaAdapter,
)
from sparkrise.modules.production.infrastructure.adapters.viral_handoff import (
    ProductionViralHandoffAdapter,
)
from sparkrise.app.observation_scope import ObservationScopeProvider
from sparkrise.modules.account.application.queries.observation_scope import AccountObservationScope
from sparkrise.modules.asset.application.queries.observation_scope import AssetObservationScope
from sparkrise.modules.account.application.queries.run_observation import AccountRunObservation
from sparkrise.modules.conversation.application.queries.run_observation import PrivateRunObservation
from sparkrise.modules.asset.application.queries.run_observation import build_run_observation as asset_reader
from sparkrise.modules.plan.application.queries.run_observation import build_run_observation as plan_reader
from sparkrise.modules.production.application.queries.run_observation import build_run_observation as production_reader
from sparkrise.modules.distribution.application.queries.run_observation import build_run_observation as distribution_reader
from sparkrise.modules.insight.application.queries.run_observation import build_run_observation as insight_reader
from sparkrise.modules.viral.application.queries.run_observation import build_run_observation as viral_reader

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine

    from sparkrise.modules.account.application.ports.authorization import (
        AuthorizationPort,
    )
    from sparkrise.modules.account.application.ports.points import PointsPort
    from sparkrise.modules.account.application.ports.pricing import PricingPort
    from sparkrise.modules.asset.application.ports.brand_rule import BrandRulePort
    from sparkrise.modules.account.application.ports.workbench import Counter
    from sparkrise.modules.ai.application.ports.model_catalog import AiModelCatalogPort
    from sparkrise.modules.asset.application.ports.business_node_lookup import (
        BusinessNodeLookupPort,
    )
    from sparkrise.modules.plan.application.ports.export_records import ExportRecordPort
    from sparkrise.modules.plan.application.ports.suggestion_apply import (
        SuggestionApplyPort,
    )
    from sparkrise.modules.production.application.ports.render_media import (
        RenderMediaPort,
    )
    from sparkrise.modules.production.application.ports.viral_handoff import (
        ViralHandoffPort,
    )


@dataclass(frozen=True)
class Ports:
    """web 进程装配好的跨模块端口。"""

    #: account：点数冻结/结算/释放
    points: PointsPort
    #: account：按 action_key 读服务端定价（只读，不冻结不结算）
    pricing: PricingPort
    #: asset：品牌禁用词/规则检查（命中抛 E2002）
    brand_rule: BrandRulePort
    #: 工作台四卡计数（plan/production/distribution/insight 各一个）
    pending_confirmation_counter: Counter
    generating_task_counter: Counter
    pending_publish_counter: Counter
    report_counter: Counter
    #: production：把 viral 版本接成生成任务
    viral_handoff: ViralHandoffPort
    #: ai：模型目录只读视图（`AS-21` 交集的一半）
    model_catalog: AiModelCatalogPort
    #: asset → plan：导出记录（`PL-08` 建/完成、`PL-11` 查）
    export_records: ExportRecordPort
    #: account：当前授权只读复核（跨模块写前重验，不返回行/会话）
    authorization: AuthorizationPort
    #: plan：应用 insight 建议（`IN-07` 唯一写入口；plan 自开 UoW）
    suggestion_apply: SuggestionApplyPort
    observation_scope: ObservationScopeProvider | None = None
    observations: Mapping[str, ObservationPort] = field(default_factory=dict)
    private_observations: PrivateRunObservation | None = None
    #: asset → production：brandvault 出片的品牌 / 素材解析与结算前许可复核
    render_media: RenderMediaPort | None = None
    #: asset → conversation：业务节点存在性只读复核（D-2 CH-01 建会话）
    business_node_lookup: BusinessNodeLookupPort | None = None


def build_ports(engine: AsyncEngine) -> Ports:
    """按 engine 构造全部跨模块端口。**engine 未就绪时不要调用**。"""
    points = AccountPointsPort(engine)
    pricing = AccountPricingPort(engine)
    brand_rule = AssetBrandRulePort(engine)
    pending_confirmation_counter = PlanPendingConfirmationCounter(engine)
    generating_task_counter = ProductionGeneratingTaskCounter(engine)
    pending_publish_counter = DistributionPendingPublishCounter(engine)
    report_counter = InsightReportCounter(engine)
    node_subtree = AssetNodeSubtreePort(engine)
    private = PrivateRunObservation(engine)
    authorization = AccountAuthorizationAdapter(engine, node_subtree=node_subtree)
    return Ports(
        points=points,
        pricing=pricing,
        brand_rule=brand_rule,
        pending_confirmation_counter=pending_confirmation_counter,
        generating_task_counter=generating_task_counter,
        pending_publish_counter=pending_publish_counter,
        report_counter=report_counter,
        # 交接必须能冻结点数，所以把 points 注入进去——
        # 而不是让 production 自己去找 account 的实现。
        viral_handoff=ProductionViralHandoffAdapter(engine, points=points),
        # 目录端口只读、自带 engine 开自己的 UoW（不共享 asset 的 Session）
        model_catalog=AiModelCatalogAdapter(engine),
        # 导出记录端口同样自带 UoW（`AGENTS.md`：禁止跨模块共享 Session）
        export_records=AssetExportRecordAdapter(engine),
        # 当前写权复核：plan 只认 Protocol，不查 account_* 表
        authorization=authorization,
        # 应用建议：注入 account 的授权端口（而非让 plan 自己找实现）
        suggestion_apply=PlanSuggestionApplyAdapter(engine, authz=authorization),
        observation_scope=ObservationScopeProvider(AccountObservationScope(engine), AssetObservationScope(engine)),
        observations=MappingProxyType({
            "account": AccountRunObservation(engine), "asset": asset_reader(engine), "plan": plan_reader(engine),
            "production": production_reader(engine), "distribution": distribution_reader(engine),
            "insight": insight_reader(engine), "viral": viral_reader(engine), "conversation": private,
        }),
        private_observations=private,
        render_media=AssetRenderMediaAdapter(engine),
        business_node_lookup=AssetBusinessNodeLookupAdapter(engine),
    )
