# SparkRise数据库部署入口与完整数据字典

核对日期：2026-12-15。本目录文档对应同目录冻结SQL；新增文档未执行SQL、连接数据库、改授权或部署。正式Git目录是提交与部署交付目录，开发目录保留相同结构文档；本次不反向覆盖任何迁移代码差异。

## 1. 生产到底用哪些初始化脚本

**不是任选一份：四批DDL加一份finalize共同构成首次建表基线，必须按顺序完成。**

| 顺序 | 文件 | 当前职责 | 本次实际统计 |
| --- | --- | --- | --- |
| 建库前置 | [01-create-domains.sql](../deploy/init/mysql/01-create-domains.sql) | 仅CREATE DATABASE sparkrise，不创建业务表、运行账号或权限 | 1个业务库 |
| 1 | [ddl-DB-01.sql](ddl-DB-01.sql) | 本批表、索引与同批FK（含批内延迟ALTER） | 79表 / 1520列 / 44个FK |
| 2 | [ddl-DB-02.sql](ddl-DB-02.sql) | 本批表、索引与同批FK（含批内延迟ALTER） | 27表 / 488列 / 68个FK |
| 3 | [ddl-DB-03.sql](ddl-DB-03.sql) | 本批表、索引与同批FK（含批内延迟ALTER） | 62表 / 1365列 / 61个FK |
| 4 | [ddl-DB-04.sql](ddl-DB-04.sql) | 本批表、索引与同批FK（含批内延迟ALTER） | 21表 / 450列 / 16个FK（含 W0 新增 insight_market_query/call/evidence/budget 四表） |
| 5 | [ddl-99-finalize.sql](ddl-99-finalize.sql) | 跨批物理FK补齐，不新增表 | 0表 / 0列 / 38个FK |

批次对应业务：DB-01为身份/配置/消息幂等等基础；DB-02为素材/层级/版本/规划脚本等；DB-03为运行/步骤/AI费用/生产与点数事务等；DB-04为分发/指标/仿写及私聊业务实体等。按实际每表批次查下方索引，不能仅凭模块名决定执行哪个文件。

finalize的“跨批”是脚本批次间依赖，**不是跨模块或跨库外键**。九个模块仍在一个sparkrise库内，以表前缀区分。

现有MySQL Compose把init/mysql挂到镜像初始化目录，该文件对既有安装不改库；应用worker/web启动也不会替你执行以上四批DDL。不能只启动MySQL容器就认定业务表已齐。

## 2. Alembic负责什么

入口：[alembic.ini](alembic.ini)、[env.py](migrations/env.py)、[0001_baseline.py](migrations/versions/0001_baseline.py)；迁移镜像：[Dockerfile.migrate](../deploy/Dockerfile.migrate)。

- 当前0001_baseline是**既有185表的校验和版本标记**，upgrade()不含建表DDL。先在批准的新空目标完成建库/四批/finalize，再执行受审基线登记。
- 现实现upgrade和stamp都会先检查既有表集合、列名/类型/可空、PK、必要索引和FK；空库或结构不符不能盖章，离线模式被拒绝。不要用stamp绕过检查。
- 当前验证器不等于完整schema验证：未逐项比较COMMENT、DEFAULT、所有排序规则/生成表达式、所有业务CHECK及额外索引；仍须比对SHOW CREATE与本文字典。
- 迁移仅用sr_migrate和sparkrise；SPARKRISE_DB_PASSWORD_FILE为仓库外、受限权限口令文件，CA由SPARKRISE_DB_SSL_CA_FILE提供。生产证书链与主机名均须校验，不放行明文或ENV口令。
- alembic.ini历史注释里的autogenerate示例不是已可用自动迁移能力：当前target_metadata=None，不作为生产生成入口；migrations/README只是一行通用占位，不能作为部署依据。
- baseline downgrade明确拒绝破坏性回退。以后升级须提交真实版本脚本与expand/backfill/cutover/contract及兼容回退，不能靠重放初始化SQL改现库。

本说明不给未知服务器/身份的可执行部署指令；实际DDL/授权/数据操作仍须具体目标和批准计划。

## 3. 首次生产安装的检查顺序

1. 冻结目标环境、MySQL8.4、发布镜像/SQL SHA、库状态、TLS、独立迁移身份及批准证据；任何已有数据先确认备份与恢复路径，不能擅自清库。
2. 创建sparkrise，按§1逐份执行四批，再执行finalize；记录每步结果，失败立即停下定位。**不能用db/*.sql或递归整目录执行代替明确文件清单。**
3. 以同一冻结基线核189表、3823列、227FK、字段注释/默认/索引及字符集；之后以受审迁移入口完成0001_baseline登记。Alembic自己的alembic_version另计。
4. 运行身份权限按批准manifest精确授表/列、私网host与TLS，执行真实正反向权限验证；当前校验器只做计划校验，不apply。
5. 业务种子/首位客户邀请/平台身份/价格/预算/业务层级等是另一个受控初始化阶段，DDL建表不等于这些已初始化。bootstrap工具和seed脚本必须先核用途、参数、幂等/批准与目标，不整目录运行、不创建默认密码或无证据赠点。
6. 最后做应用真实读写、重复命令/并发、原费用/消息隔离、备份恢复验收，满足准入才开放客户流量。完整部署边界见[部署说明](../deploy/README.md)。

## 4. 哪些不要误当生产初始化入口

| 制品 | 定位 |
| --- | --- |
| [grants目录](grants/README.md)下八份旧SQL | 旧宽CRUD授权对比材料，明确禁止直接当生产权限清单；不执行整目录 |
| tools/schema生成器 | 设计期生成冻结制品的工具，不是线上自动建表；它依赖未提交的设计源，生产使用已审SQL，不重新从缺失资料生成 |
| migration_entity_ownership_map | 旧数据导入预留，本次不创建；[预留说明](dictionary/RESERVED-AND-METADATA.md) |
| DB-05 | 设计阶段的容量/恢复验收，不是本目录遗漏了一份ddl-DB-05.sql |
| schema/expanded_foreign_keys.json | 外键展开对照清单，不是SQL、不是自动修库脚本 |

CREATE TABLE IF NOT EXISTS并不证明整个批次可安全重放：批内还有未做存在保护的ALTER ADD CONSTRAINT。finalize按约束名判断存在，不能证明同名旧约束定义正确。任何部分成功后应先核实际结构/原执行记录，再给精确续跑计划；不使用--force跳过错误或关闭FK检查制造“通过”。

## 5. 表数、字段数与分模块字典

| 口径 | 数量 | 含义 |
| --- | --- | --- |
| 逻辑设计定义 / 字段行 | 98 / 1875 | 包括13种可复用模板和1个导入预留定义（26§14/§15口径） |
| 规划物理位置 | 190 | 包括未激活的migration_entity_ownership_map |
| 当前冻结DDL激活表 / 展开字段 | 189 / 3823 | 模板按模块展开后的实际CREATE TABLE与列（DDL 实测，含4张市场表）；不是云端实测表数 |
| 关系定义 | 449 | 189个FK定义 + 260个LR定义（26§14/§15） |
| 当前展开物理FK / LR | 227 / 618 | 按26定义展开：227个物理FK实例（[展开清单](schema/expanded_foreign_keys.json)），五份SQL已安装227条（189条批次内联含批内延迟ALTER + 38条 finalize），与清单逐项一致；LR展开618条（260 LR定义，不含REL-107/108两条预留）；不把LR当数据库约束 |

| 模块 | 激活表数 | 展开列数 | 用途与完整字典 |
| --- | --- | --- | --- |
| account | 25 | 408 | [账号、租户、权限、点数与现金](dictionary/account.md) |
| asset | 43 | 814 | [素材库、层级、素材版本、检索与产物](dictionary/asset.md) |
| plan | 16 | 357 | [营销规划、日历内容与脚本版本](dictionary/plan.md) |
| production | 16 | 371 | [内容生成、编辑与镜头重生成](dictionary/production.md) |
| distribution | 17 | 376 | [平台授权、发布、回执与动态凭据](dictionary/distribution.md) |
| insight | 24 | 505 | [指标导入、同步、观测与分析报告](dictionary/insight.md)（含 W0 新增4张市场表） |
| viral | 16 | 348 | [爆款素材分析与仿写](dictionary/viral.md) |
| ai | 16 | 307 | [模型目录、供应商调用与费用预算](dictionary/ai.md) |
| conversation | 16 | 335 | [本人私有对话、轮次与消息](dictionary/conversation.md) |

每张表均包含用途、所属模块/批次、生命周期、全部字段类型/可空/默认/注释/应用规则、实际主键/索引、出入向物理FK及出向逻辑引用。详见[完整关系、ER示意和449条定义](RELATIONSHIPS.md)（2027-01-01 按26与冻结DDL重生成：189表/449关系定义/227个FK实例（DDL已安装227）/618条LR展开）；字段JSON结构及JS-01～JS-22见[字段约定](FIELD-CONVENTIONS.md)。

**DDL 与 26 的差异现状（2027-01-01 已修部分见下，剩余差异待裁决）**：2027-01-01 已补 `db/ddl-DB-04.sql` 中 `insight_market_evidence` 的 REL-449（tenant_id, query_id→insight_market_query）与 REL-450（tenant_id, call_id→insight_market_call）两条 FK 及子索引 `idx_market_evidence_call`，`viral_viral` 补 `source_text_type`/`source_evidence_ref` 两列且 `status` 默认对齐 26（`imported`），`tools/schema/gen_ddl.py` 头部注释改为 98/1875/227；26 的 DBT-035 补 `points_reservation_id`/`points_reserved` 两列（与 DDL-015 线上 ALTER 及代码一致），总字段 1873→1875。**仍未统一（26 与冻结 DDL 不一致，本轮未改）**：DB-04 的 4 张 `insight_market_*` 表是手工维护段（不是 gen_ddl.py 逐字输出），与 26 仍有差异——`insight_market_query.provider_version`、`insight_market_evidence.provider_version/license_version/content_type`、`insight_market_budget.limit_credits/reserved_credits/used_credits` 在 DDL 带 DEFAULT（`''`/`'video'`/`0`），26 为 NOT NULL 无默认；`insight_market_call.sent_at`、`insight_market_evidence.call_id/expires_at` 在 DDL 可空，26 为 NOT NULL；`insight_market_call` 的索引名/集合不同（DDL `uk_market_call_query_attempt`+`idx_market_call_query`，26 为 `uk_market_call_attempt`+`idx_market_call_reconcile`）；`insight_market_budget` 的 DDL `uk_market_budget` 是 (tenant_id, purpose, window_date) 而 26 中 `uk_market_budget`/`uk_market_budget_tenant_id` 重复为 (tenant_id, budget_id)、另有 `uk_market_budget_window`；DDL 的 `result_items/result_warnings/session_summary/cost_summary` 写 `NULL DEFAULT NULL`。其中 `sent_at` 可空（受理时 planned call 不写 sent_at）与 `provider_version` 有默认值（query 插入不写该列）是当前代码写入所依赖，与 26 的 NOT NULL/无默认直接冲突，需裁决后统一改 26 或改代码，再重生成 DDL。`db/ddl-DB-04.sql` 头部“外键：22”是生成器口径（含 6 条跨批 FK 在 finalize 安装），文件内实际 16 条。

## 6. 通用字段、权限与数据约定

- account/tenant/workspace/library/business_node分别是登录身份、租户、工作空间、素材库和可变业务目录节点；公司/品牌/产品属于asset节点profile，不把公司直接等同tenant。
- tenant_id等范围列必须来自可信身份与当前授权；ID存在或FK通过不证明允许访问。客户/管理realm隔离；conversation额外强制本人account与会话/删除墓碑，不给租户管理员通读私聊。
- ID通常为VARCHAR(150) ascii/ascii_bin稳定不透明ID；时间DATETIME(6)用UTC，应用显式写入。金额DECIMAL(18,6)+currency，点数BIGINT；实际列以逐表DDL为准。
- revision是条件更新修订号；version_no是业务不可变版本；lease epoch/token负责旧执行者隔离，不能互相替代。历史输入/脚本/许可/价格使用冻结版本和hash，不用当前配置补历史。
- JSON列不是任意对象：按版本化schema、字段白名单、容量/权限验证；不存原密钥、永久签名URL或执行脚本。静态Secret在仓库/镜像外，动态OAuth只落distribution_credential_version密文及引用。
- 物理FK全部RESTRICT，无跨模块FK；跨模块禁止共享ORM/Session和SQL JOIN，走授权port、快照、可靠事件和对账。
- 当前DDL**没有CHECK约束**。状态枚举、非负/范围/树无环/双方审批/快照匹配等设计规则，不能被本文写成数据库已强制；必须核实现与真实测试。生成列、UK/PK/FK只能提供它们实际表达的约束。
- 运行应用连接预算18仅对应当前拓扑，迁移/备份/Nacos等另计；表多不等于允许全库reader或所有worker共用root。账本/费用/历史不可级联清除，unknown不等于失败或免费。

## 7. 当前核对证据与未验证

2027-01-01 按26与冻结DDL重生成字典、RELATIONSHIPS.md与展开清单：逐表核对189表3823列（DDL实测），DDL内227个FK约束与展开清单227条逐一对应；所有出向引用的父表/列存在且物理FK不跨模块。PK、实际索引及生成表达式从SQL提取展示。没有连接MySQL/云端，没有执行DDL/迁移/授权或容量与恢复测试。

两目录DDL与FK清单相同；迁移env.py存在正式目录新增dev/staging显式主机名例外的差异，本次不覆盖源码。两者生产默认都要求校验主机名，本文仅说明生产共同约束。

以下SHA256锁定本次核对输入；后续SQL/迁移改变必须同步文档并重新校验。开头旧DDL头部计数/源hash只是历史生成信息，本节按文件当前实际内容核算，不用旧数字代替清点。

| 输入 | SHA256 |
| --- | --- |
| [db/ddl-DB-01.sql](ddl-DB-01.sql) | `b8bc66cb884953246d782fbcb029674f835ae60c2b276b8264f6a49ecee9c11e` |
| [db/ddl-DB-02.sql](ddl-DB-02.sql) | `a6afdd1b6f01ab13ae3ba1b8b48b9444e92425d9ff8d0422b50a81f4adf7f530` |
| [db/ddl-DB-03.sql](ddl-DB-03.sql) | `526e0a449d1f9eddb92417385424cf1f768a5bc7b645b668208962c146db72e5` |
| [db/ddl-DB-04.sql](ddl-DB-04.sql) | `d25f068cb9a097a52c99545e455faf378fded808c79cf0a3a5cbd06a6701d967` |
| [db/ddl-99-finalize.sql](ddl-99-finalize.sql) | `746855dd0856482a93bb87d31d3ef975f22938af18b209432ee3aa834d5036fe` |
| [db/schema/expanded_foreign_keys.json](schema/expanded_foreign_keys.json) | `4d9c9831ac05b7f8c77adad78411d06e0c8cac2639f314b8aef39c2e360b1c29` |
| [db/migrations/env.py](migrations/env.py) | `305d45cdf8035708827679a32707852f86654b9cf6c4db10ef178e2016fe9bd3` |
| [db/migrations/66-expand.sql](migrations/66-expand.sql) | `7a449b781e272ec5111725a62cf30db623232d5505658256b15077cce888fe4c` |
| [db/migrations/versions/0001_baseline.py](migrations/versions/0001_baseline.py) | `6bc42107fedd7a012da257faccf101a32fe111d11861ba62b592665720461702` |
| [db/alembic.ini](alembic.ini) | `fea0443ed0252359ab50e90ecd5ae3d35e8abd887b6c2c89d70b777368ca4264` |
| [deploy/init/mysql/01-create-domains.sql](../deploy/init/mysql/01-create-domains.sql) | `b3f194cc6f68e8c459e84e2d74425f7237630b769951e79f6bb4e5c6b3a3a480` |
| [deploy/Dockerfile.migrate](../deploy/Dockerfile.migrate) | `668f983aab2e429e99e25819f29fd128c9f2f6d68e1c6d7f056b7a783df5fdb1` |
| [deploy/README.md](../deploy/README.md) | `a80956ba624db67dde13f00dbdca61cba5267973061fcdca42edcf094dca66bd` |
| [db/grants/README.md](grants/README.md) | `e24e5f859a539748e2e97b70abababd3813d73ccd7fd83cecf12c817e0641f6d` |

剩余验证：在批准的隔离MySQL环境核SHOW CREATE/COMMENT/DEFAULT/生成列/索引/FK及实际权限，完成首次安装、部分失败续跑、并发/幂等/账本/隐私与备份恢复。文档完整不代表生产已经部署完整。
