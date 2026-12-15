# ai模块数据库字典

日期：2026-12-15。用途：模型目录、供应商调用与费用预算。本模块16张激活表，307列。返回[数据库入口](../README.md)；[完整关系说明](../RELATIONSHIPS.md)。

本文件是冻结DDL的阅读投影；类型/NULL/默认/键来自SQL，业务规则来自字段设计源，应用规则不冒充数据库CHECK。无真实数据库连接或生产验收。字段中的JS编号与通用规则见[字段约定](../FIELD-CONVENTIONS.md)。

## 表目录

- [ai_alert_record：本域告警状态（ai 实例）](#ai_alert_record)
- [ai_budget_account：供应商费用预算](#ai_budget_account)
- [ai_budget_reservation：供应商费用预约](#ai_budget_reservation)
- [ai_configuration_binding：受控配置生效绑定及版本守卫（ai 实例）](#ai_configuration_binding)
- [ai_configuration_version：受控配置文档版本（ai 实例）](#ai_configuration_version)
- [ai_dead_letter：本域死信（ai 实例）](#ai_dead_letter)
- [ai_idempotency_record：命令幂等记录（ai 实例）](#ai_idempotency_record)
- [ai_inbox_receipt：消费去重回执（ai 实例）](#ai_inbox_receipt)
- [ai_model_version：模型能力版本](#ai_model_version)
- [ai_outbox_event：可靠发件箱（ai 实例）](#ai_outbox_event)
- [ai_prompt_version：提示词版本](#ai_prompt_version)
- [ai_provider_account：模型供应商凭据元数据](#ai_provider_account)
- [ai_provider_call：供应商叶子调用](#ai_provider_call)
- [ai_provider_callback：供应商回调](#ai_provider_callback)
- [ai_provider_cost_entry：供应商费用流水](#ai_provider_cost_entry)
- [ai_workflow_definition：工作流版本](#ai_workflow_definition)

<a id="ai_alert_record"></a>

## ai_alert_record — 本域告警状态（ai 实例）

**表含义**：告警去重、送达/恢复与次数，非业务成功真值。

**逻辑定义**：DBT-066；**所属模块**：ai；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行545）；**字段数**：24。

**生命周期**：发送失败仍告警可见；平台级操作不伪造客户tenant。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`alert_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `alert_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域告警状态主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；IX组成列 |
| `alert_type` | VARCHAR(512) | 否 | 未声明DB默认 | 告警类别；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：queue_growth, zombie_consumer, task_fail_rate, gpu_usage, points_anomaly, storage_spike, cdn_spike, slow_query, backup_failed, dead_letter, event_collect_failed | — |
| `detail` | JSON | 否 | 未声明DB默认 | 结构化详情；本域告警状态的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `owner_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务拥有模块；本域告警状态的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `run_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 告警关联运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `dedup_key` | BINARY(32) | 否 | 未声明DB默认 | 告警归一去重指纹；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `severity` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 告警严重度；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：info, warning, error, critical | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：open, acknowledged, resolved | IX组成列 |
| `delivery_status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 通知通道送达状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, sent, failed | IX组成列 |
| `occurrences` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 告警累计发生次数；本域告警状态的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `first_seen_at` | DATETIME(6) | 否 | 未声明DB默认 | 告警首次出现时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `last_seen_at` | DATETIME(6) | 否 | 未声明DB默认 | 告警最近出现时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `resolved_at` | DATETIME(6) | 是 | NULL | 对账或告警闭环时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `trace_id` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 链路追踪标识；本域告警状态的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `scope_kind` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 范围类别；具体允许值见本行枚举规则 | 赋值：无；应用显式写入；规则：允许值：tenant, platform | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受认证上下文产生的技术信封范围键platform或tenant:<id>；平台事件不伪造客户tenant | 赋值：无；应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `run_owner_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | run_id/run_ref的拥有服务；有运行引用时必须非空，不能把AI叶子call_id当run | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `alert_id` |
| `idx_ai_alert_record_8b7ca94` | IX | `tenant_id, library_id, created_at, alert_id` |
| `uk_ai_alert_record_396d228` | UK | `scope_key, dedup_key` |
| `idx_ai_alert_record_eb06752` | IX | `status, delivery_status, last_seen_at` |
| `idx_ai_alert_record_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-172 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-173 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-174 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-371 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |

### 应用规则与保留边界

- 告警记录、送达、确认、恢复分状态；发送失败不是已触达，按dedup_key累计次数，保留可见的delivery_status。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- conversation实例中本表由私有父run/受控根关联限定；事件/重试/死信/审计不得公开问题答案或含正文的异常，SSE读前授权父run和会话。跨域事件仅传ID/状态/费用等最小证据，不广播聊天delta。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_budget_account"></a>

## ai_budget_account — 供应商费用预算

**表含义**：租户/供应商/周期/币种的真实现金预算。

**逻辑定义**：DBT-056；**所属模块**：ai；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行92）；**字段数**：13。

**生命周期**：实际花费可超估，必须记账并停止新预约。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`budget_account_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `budget_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商费用预算主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `provider_code` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商编码；供应商费用预算的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `period_start` | DATETIME(6) | 否 | 未声明DB默认 | 规划周期开始日期；供应商费用预算的业务字段 | 赋值：无DB默认；应用写UTC时间；规则：开始必须早于结束；边界定义见本表规则 | UK组成列 |
| `period_end` | DATETIME(6) | 否 | 未声明DB默认 | 规划周期结束日期；供应商费用预算的业务字段 | 赋值：无DB默认；应用写UTC时间；规则：开始必须早于结束；边界定义见本表规则 | IX组成列 |
| `currency` | CHAR(3) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | ISO币种编码；供应商费用预算的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `limit_amount` | DECIMAL(18,6) | 否 | 未声明DB默认 | 周期预算限额；供应商费用预算的业务字段；精确十进制金额，币种由currency或pricing_currency说明 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `spent_amount` | DECIMAL(18,6) | 否 | 未声明DB默认 | 已确认费用累计；供应商费用预算的业务字段；精确十进制金额，币种由currency或pricing_currency说明 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `reserved_amount` | DECIMAL(18,6) | 否 | 未声明DB默认 | 费用预约金额；供应商费用预算的业务字段；精确十进制金额，币种由currency或pricing_currency说明 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：active, paused, closed | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `budget_account_id` |
| `uk_budget_account_26edec7` | UK | `tenant_id, budget_account_id` |
| `uk_budget_account_f331af7` | UK | `tenant_id, provider_code, period_start, currency` |
| `idx_budget_account_ca88fa7` | IX | `status, period_end` |
| `uk_budget_account_f4a0280` | UK | `tenant_id, budget_account_id, currency` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[ai_budget_reservation](ai.md#ai_budget_reservation)（REL-253，`fk_ai_budget_reservation_rel253`）；[ai_provider_cost_entry](ai.md#ai_provider_cost_entry)（REL-257，`fk_ai_provider_cost_entry_rel257`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-154 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |

### 应用规则与保留边界

- period_start<period_end，同tenant/provider/currency预算周期不可重叠；不同币种不直接相加。
- 新预约在锁下检查spent+reserved+new<=limit；实际超估仍记录真实费用、停止新预约并告警，不能用CHECK拒绝真实记账。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_budget_reservation"></a>

## ai_budget_reservation — 供应商费用预约

**表含义**：一次叶子调用的预估占用与实际结算。

**逻辑定义**：DBT-057；**所属模块**：ai；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行246）；**字段数**：12。

**生命周期**：未知不TTL盲退；与客户点数不是一个账本。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`budget_reservation_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `budget_reservation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商费用预约主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `budget_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商费用预算账户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `call_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | AI网关provider_call叶子调用标识，不是父业务run | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `reserved_amount` | DECIMAL(18,6) | 否 | 未声明DB默认 | 费用预约金额；供应商费用预约的业务字段；精确十进制金额，币种由currency或pricing_currency说明 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `settled_amount` | DECIMAL(18,6) | 否 | 未声明DB默认 | 已结算金额；供应商费用预约的业务字段；精确十进制金额，币种由currency或pricing_currency说明 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `currency` | CHAR(3) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | ISO币种编码；供应商费用预约的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：reserved, settled, released, unknown | IX组成列 |
| `expires_at` | DATETIME(6) | 否 | 未声明DB默认 | 过期时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `budget_reservation_id` |
| `uk_budget_reservation_766921a` | UK | `tenant_id, budget_reservation_id` |
| `uk_budget_reservation_b96ea00` | UK | `tenant_id, call_id` |
| `idx_budget_reservation_d5e123d` | IX | `status, expires_at` |
| `idx_budget_reservation_f4a0280` | IX | `tenant_id, budget_account_id, currency` |
| `idx_budget_reservation_081e80b` | IX | `tenant_id, call_id, currency` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_ai_budget_reservation_rel253` / REL-253 | `tenant_id, budget_account_id, currency` → [ai_budget_account](ai.md#ai_budget_account).`tenant_id, budget_account_id, currency` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_ai_budget_reservation_rel254` / REL-254 | `tenant_id, call_id, currency` → [ai_provider_call](ai.md#ai_provider_call).`tenant_id, call_id, currency` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[ai_provider_cost_entry](ai.md#ai_provider_cost_entry)（REL-258，`fk_ai_provider_cost_entry_rel258`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-155 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |

### 应用规则与保留边界

- 费用预约和call同事务生成；reserved/unknown到settled/released按状态和revision条件更新。实际结算额可高于预估，差额入费用流水并停新单。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_configuration_binding"></a>

## ai_configuration_binding — 受控配置生效绑定及版本守卫（ai 实例）

**表含义**：每owner/key/scope一行，锁定分配草稿序号与当前活动版本。

**逻辑定义**：DBT-088；**所属模块**：ai；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行607）；**字段数**：16。

**生命周期**：封版内容/历史引用保留，P0不物理清理配置历史。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`binding_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `binding_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 配置绑定守卫主键 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK |
| `owner_code` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本实例拥有域；必须与实际schema/认证owner一致 | 赋值：无；由应用显式写入；规则：允许值：account, asset, plan, production, distribution, insight, viral, ai, conversation | UK组成列；IX组成列；FK组成列 |
| `config_key` | VARCHAR(96) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 代码注册配置项，不允许任意键或任意entity属性 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `scope_kind` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 配置作用域；不是公开访问标记 | 赋值：无；由应用显式写入；规则：允许值：platform, tenant, workspace, library, business_node | — |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 非平台scope必须有可信租户；platform为NULL | 赋值：NULL；规则：本表规则及关联约束 | — |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | workspace/library/node作用域所属工作空间 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | library/node作用域所属库 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 仅business_node scope非空；同库当前授权节点 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 未显式声明（生成列） | 生成：CASE scope_kind WHEN 'platform' THEN 'platform' WHEN 'tenant' THEN CONCAT('tenant:',tenant_id) WHEN 'workspace' THEN CONCAT('workspace:',workspace_id) WHEN 'library' THEN CONCAT('library:',library_id) WHEN 'business_node' THEN CONCAT('node:',business_node_id) END / STORED | STORED生成的NULL归一作用域键，客户不可直接赋值 | 赋值：GENERATED STORED：CASE scope_kind WHEN 'platform' THEN 'platform' WHEN 'tenant' THEN CONCAT('tenant:',tenant_id) WHEN 'workspace' THEN CONCAT('workspace:',workspace_id) WHEN 'library' THEN CONCAT('library:',library_id) WHEN 'business_node' THEN CONCAT('node:',business_node_id) END；规则：platform全部scope ID为NULL；tenant仅tenant非空；workspace tenant/workspace非空；library另有library；node四ID齐全，父子归属经拥有域校验 | UK组成列；IX组成列；FK组成列 |
| `active_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 当前已发布sealed版本；未发布守卫为NULL，不能解释为开放全部 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `next_version_no` | BIGINT UNSIGNED | 否 | 1 | 下个可分配草稿版本号；持行锁递增 | 赋值：1；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 守卫行版本；分配草稿号/发布均递增，旧预览须重验 | 赋值：1；规则：本表规则及关联约束 | — |
| `activated_at` | DATETIME(6) | 是 | NULL | 最近一次持久发布的UTC时刻；不是未来定时生效 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `source_operation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 最近平台发布操作；初始化可空 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC更新时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `binding_id` |
| `idx_ai_configuration_binding_e161724` | IX | `owner_code, config_key, scope_key` |
| `uk_ai_configuration_binding_e161724` | UK | `owner_code, config_key, scope_key` |
| `idx_ai_configuration_binding_3e31b71` | IX | `owner_code, config_key, scope_key, active_version_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_ai_configuration_binding_rel394` / REL-394 | `owner_code, config_key, scope_key, active_version_id` → [ai_configuration_version](ai.md#ai_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-389 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-390 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-391 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-392 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-393 | `source_operation_id` → [account_admin_operation](account.md#account_admin_operation).`operation_id` | 0..N:1 |

### 应用规则与保留边界

- UNIQUE(owner_code,config_key,scope_key)；首次创建守卫用唯一约束/同键幂等解决竞争，再锁守卫分配版本号。
- active_version只可同owner/key/scope的sealed版本，FK保证归属，状态和兼容性由同域短事务验证；RESTRICT，不用SET NULL/CASCADE。
- 发布检查预览hash/草稿revision/当前binding revision和审批，再改指针、revision、operation结果、Outbox同拥有域UoW；跨域account操作回执独立查单，不跨库事务。
- 运行接受新命令从权威绑定选择版本，内容按version_id缓存；事件用于预热/审计，不依赖每台实例手工刷新后才生效。旧run固定其配置refs，安全撤权/停机另复核。
- P0单owner单项单scope即时发布；批量跨owner原子发布、自动定时/百分比灰度、大规模自动迁移后置，不能假装一键已全部成功。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_configuration_version"></a>

## ai_configuration_version — 受控配置文档版本（ai 实例）

**表含义**：仅承载无既有专属实体的配置项，不复制价格/模型/Prompt/业务树真值。

**逻辑定义**：DBT-087；**所属模块**：ai；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行578）；**字段数**：21。

**生命周期**：封版内容/历史引用保留，P0不物理清理配置历史。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`config_version_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `config_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 不可复用配置版本ID | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `owner_code` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本实例拥有域；必须与实际schema/认证owner一致 | 赋值：无；由应用显式写入；规则：允许值：account, asset, plan, production, distribution, insight, viral, ai, conversation | UK组成列；IX组成列 |
| `config_key` | VARCHAR(96) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 代码注册配置项，不允许任意键或任意entity属性 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `scope_kind` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 配置作用域；不是公开访问标记 | 赋值：无；由应用显式写入；规则：允许值：platform, tenant, workspace, library, business_node | — |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 非平台scope必须有可信租户；platform为NULL | 赋值：NULL；规则：本表规则及关联约束 | — |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | workspace/library/node作用域所属工作空间 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | library/node作用域所属库 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 仅business_node scope非空；同库当前授权节点 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 未显式声明（生成列） | 生成：CASE scope_kind WHEN 'platform' THEN 'platform' WHEN 'tenant' THEN CONCAT('tenant:',tenant_id) WHEN 'workspace' THEN CONCAT('workspace:',workspace_id) WHEN 'library' THEN CONCAT('library:',library_id) WHEN 'business_node' THEN CONCAT('node:',business_node_id) END / STORED | STORED生成的NULL归一作用域键，客户不可直接赋值 | 赋值：GENERATED STORED：CASE scope_kind WHEN 'platform' THEN 'platform' WHEN 'tenant' THEN CONCAT('tenant:',tenant_id) WHEN 'workspace' THEN CONCAT('workspace:',workspace_id) WHEN 'library' THEN CONCAT('library:',library_id) WHEN 'business_node' THEN CONCAT('node:',business_node_id) END；规则：platform全部scope ID为NULL；tenant仅tenant非空；workspace tenant/workspace非空；library另有library；node四ID齐全，父子归属经拥有域校验 | UK组成列；IX组成列 |
| `version_no` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 同owner/key/scope递增版本号，允许留空洞；从绑定守卫分配 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `schema_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 代码注册的配置schema版本，不允许用户上传schema执行逻辑 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `document` | JSON | 否 | 未声明DB默认 | JS-20受限结构化配置；不含Secret/任意代码或客户原文 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `document_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范化document的SHA256 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 草稿/封版/归档；是否活动只由binding指针决定 | 赋值：无；由应用显式写入；规则：允许值：draft, sealed, retired | — |
| `created_by_actor_type` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 认证操作者类型 | 赋值：无；由应用显式写入；规则：允许值：platform_operator, service, account | — |
| `created_by_actor_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可信操作者ID；MG不能客户端自报account | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `source_operation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 平台配置写对应admin_operation；只初始化/已注册客户业务分支可空 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `sealed_at` | DATETIME(6) | 是 | NULL | 封版时刻；sealed内容不可改 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC更新时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 本版本行乐观锁；预览/封版检查 | 赋值：1；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `config_version_id` |
| `idx_ai_configuration_version_e161724` | IX | `owner_code, config_key, scope_key` |
| `uk_ai_configuration_version_106c04f` | UK | `owner_code, config_key, scope_key, version_no` |
| `uk_ai_configuration_version_263ea5c` | UK | `owner_code, config_key, scope_key, config_version_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[ai_configuration_binding](ai.md#ai_configuration_binding)（REL-394，`fk_ai_configuration_binding_rel394`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-384 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-385 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-386 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-387 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-388 | `source_operation_id` → [account_admin_operation](account.md#account_admin_operation).`operation_id` | 0..N:1 |

### 应用规则与保留边界

- 每个key先在拥有域注册schema/允许scope/默认与合成规则/审批/硬界/生效方式。UI配置目录不是任意JSON表编辑器。
- UNIQUE(owner_code,config_key,scope_key,version_no)，版本号从configuration_binding.next_version_no的根锁分配，不使用MAX+1竞态。
- draft可改，sealed后document/hash/schema/scope不可改；活动或历史引用的封版不能归档/删除，P0不做历史物理GC。
- platform scope不是公开；MG仍需平台岗位/MFA/审批，客户读取只走专用安全DTO。scope字段组合CHECK/生成列和服务端父子归属同时校验。
- 原business_policy/model_version/prompt_version/workflow_definition/hierarchy_schema仍专属权威；不得把同一事实再写本表。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_dead_letter"></a>

## ai_dead_letter — 本域死信（ai 实例）

**表含义**：投递/任务失败后的安全重放证据与审批命令。

**逻辑定义**：DBT-068；**所属模块**：ai；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行632）；**字段数**：27。

**生命周期**：不能删consumer掩盖pending，重放不绕权限幂等。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`dead_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `dead_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域死信主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；IX组成列 |
| `source_message_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源消息标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `task_type` | VARCHAR(512) | 否 | 未声明DB默认 | 历史任务类型或受控业务任务类别；本域死信的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `ref_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 历史业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `payload` | JSON | 否 | 未声明DB默认 | 版本化事件载荷；本域死信的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `error_code` | VARCHAR(512) | 是 | NULL | 标准错误码；本域死信的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `failed_at` | DATETIME(6) | 否 | 未声明DB默认 | 失败时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `source_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源业务拥有模块的规范编码，必须来自认证事件信封而非用户字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `consumer_name` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 稳定消费者名称；本域死信的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `attempt_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本域执行尝试标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `message_schema_version` | INT UNSIGNED | 否 | 未声明DB默认 | 原消息协议版本；本域死信的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `payload_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范载荷SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `replay_command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 死信重放命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：open, replaying, resolved, discarded | — |
| `resolved_at` | DATETIME(6) | 是 | NULL | 对账或告警闭环时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `scope_kind` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 范围类别；具体允许值见本行枚举规则 | 赋值：无；应用显式写入；规则：允许值：tenant, platform | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受认证上下文产生的技术信封范围键platform或tenant:<id>；平台事件不伪造客户tenant | 赋值：无；应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `run_owner_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | run_id/run_ref的拥有服务；有运行引用时必须非空，不能把AI叶子call_id当run | 赋值：NULL；规则：本表规则及关联约束 | — |
| `legacy_queue_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 历史导入队列ID；与source_message_id命名空间区分，避免把旧queue_id当新事件ID；预留导入映射，新站不填也不作为授权或业务主键 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `dead_id` |
| `idx_ai_dead_letter_03c2356` | IX | `tenant_id, library_id, created_at, dead_id` |
| `uk_ai_dead_letter_412e759` | UK | `scope_key, source_service, consumer_name, source_message_id` |
| `idx_ai_dead_letter_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-169 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-170 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-171 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-370 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |

### 应用规则与保留边界

- 平台信封允许tenant=NULL但scope_key=platform；run引用带run_owner_service，AI叶子call不能冒充父run。
- 重放需独立command/批准/审计、重新鉴权/预算，不能清空pending或删日志证明已恢复。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- conversation实例中本表由私有父run/受控根关联限定；事件/重试/死信/审计不得公开问题答案或含正文的异常，SSE读前授权父run和会话。跨域事件仅传ID/状态/费用等最小证据，不广播聊天delta。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_idempotency_record"></a>

## ai_idempotency_record — 命令幂等记录（ai 实例）

**表含义**：请求hash与结果/unknown，防API重试重复副作用。

**逻辑定义**：DBT-069；**所属模块**：ai；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行667）；**字段数**：18。

**生命周期**：保留覆盖最长重试/外部任务，敏感响应不存原文。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`record_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `record_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 命令幂等记录主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `caller_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 发起调用或命令的可信服务；命令幂等记录的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `operation` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 操作类型；命令幂等记录的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `key_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `raw_key` | VARCHAR(255) | 否 | 未声明DB默认 | 非敏感幂等原始键；命令幂等记录的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `request_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：processing, succeeded, failed, unknown | IX组成列 |
| `owner_token` | CHAR(36) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 幂等处理者随机令牌；更新必须同时校验请求hash和处理所有权 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `lease_until` | DATETIME(6) | 是 | NULL | 租约截止时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `http_status` | SMALLINT UNSIGNED | 是 | NULL | 已处理请求的HTTP状态；命令幂等记录的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `response_ref` | JSON | 是 | 未声明DB默认 | 脱敏响应快照或结果引用；命令幂等记录的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：NULL；规则：本表规则及关联约束 | — |
| `expires_at` | DATETIME(6) | 否 | 未声明DB默认 | 过期时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `scope_kind` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 范围类别；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：tenant, platform | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受认证上下文产生的技术信封范围键platform或tenant:<id>；平台事件不伪造客户tenant | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `record_id` |
| `uk_ai_idempotency_record_a7ba3e7` | UK | `scope_key, caller_service, operation, key_hash` |
| `idx_ai_idempotency_record_d9a78ec` | IX | `status, lease_until` |
| `idx_ai_idempotency_record_2d21d1c` | IX | `expires_at` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-132 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |

### 应用规则与保留边界

- scope_key/caller/operation/key_hash唯一；同键不同request_hash拒绝。processing租约回收先查已提交副作用，unknown不自动重试付费。
- response_ref只能脱敏快照/对象引用；raw_key强制非敏感不透明格式，不能填JWT/邮箱，过期策略覆盖最长业务重试。
- customer命令key_hash对realm+tenant+当前account+operation+原key规范hash；读取回执前先授权父对象。其他用户即使复用相同原key也不能读取私有响应；raw_key仅随机技术键不得含问题。
- insight内部metric_increment_row不同于浏览器入口：key_hash由tenant/platform_account/data_source/caliber/window/source_event_id规范hash，不含导入人/文件/attempt；request_hash绑定事件内容。同ID同内容只返回原结果，异内容冲突隔离。回执与metric投影同本域事务；对应窗口/来源事实仍保留或可能恢复时不因expires_at清理该类回执，须通过持久保留/恢复水位门禁。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_inbox_receipt"></a>

## ai_inbox_receipt — 消费去重回执（ai 实例）

**表含义**：本域消费事件与业务改动同事务去重。

**逻辑定义**：DBT-070；**所属模块**：ai；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行693）；**字段数**：14。

**生命周期**：同ID不同hash拒绝，来源服务参与唯一范围。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`receipt_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `receipt_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 消费去重回执主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `consumer_name` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 稳定消费者名称；消费去重回执的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `event_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 客户产品埋点标识；参见本表关系/跨域引用约束 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `source_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源业务拥有模块的规范编码，必须来自认证事件信封而非用户字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `payload_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范载荷SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：processing, processed, failed, unknown | IX组成列 |
| `result_ref` | VARCHAR(1024) | 是 | NULL | 结果受控引用；消费去重回执的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `processed_at` | DATETIME(6) | 是 | NULL | 消费处理完成时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `scope_kind` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 范围类别；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：tenant, platform | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受认证上下文产生的技术信封范围键platform或tenant:<id>；平台事件不伪造客户tenant | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `receipt_id` |
| `uk_ai_inbox_receipt_7899add` | UK | `scope_key, source_service, consumer_name, event_id` |
| `idx_ai_inbox_receipt_04554ae` | IX | `status, created_at` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-131 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |

### 应用规则与保留边界

- 去重范围含scope_key/source_service/consumer/event_id；同ID不同hash告警拒绝，不能吞成成功。
- 消费引起业务变更和processed回执同域事务；需外呼时写子command/Outbox，不在事务内等待外部系统。
- conversation实例中本表由私有父run/受控根关联限定；事件/重试/死信/审计不得公开问题答案或含正文的异常，SSE读前授权父run和会话。跨域事件仅传ID/状态/费用等最小证据，不广播聊天delta。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_model_version"></a>

## ai_model_version — 模型能力版本

**表含义**：可调用能力、适配器、价格和地域策略快照。

**逻辑定义**：DBT-058；**所属模块**：ai；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行157）；**字段数**：22。

**生命周期**：版本不可变，退役禁新调用而非删历史。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`model_version_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `model_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 模型能力版本主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK |
| `catalog_scope` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目录作用域global或tenant，平台目录只有平台服务身份可写 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `owner_tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 租户私有目录的所有者；global必须NULL，tenant必须非空 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目录归一范围键platform或tenant:<id>；与catalog_scope/owner_tenant_id一致，避免NULL唯一键漏洞 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `legacy_model_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 旧模型目录标识；模型能力版本的业务字段；预留导入映射，新站不填也不作为授权或业务主键 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `provider_code` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商编码；模型能力版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `model_code` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商模型编码；模型能力版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `version_tag` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 不可变版本标签；模型能力版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `capabilities` | JSON | 否 | 未声明DB默认 | 模型能力与模态约束；模型能力版本的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `input_schema_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 输入协议版本；模型能力版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `pricing` | JSON | 否 | 未声明DB默认 | 模型计价单位与价格版本；模型能力版本的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `currency` | CHAR(3) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | ISO币种编码；模型能力版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `region_policy` | JSON | 否 | 未声明DB默认 | 允许的数据地域与出口策略；模型能力版本的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：draft, active, retired, disabled | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `provider_account_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | AI网关供应商账号元数据标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `adapter_type` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 适配器类型；模型能力版本的业务字段 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `adapter_key` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受控适配器注册键；模型能力版本的业务字段 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `adapter_config` | JSON | 否 | 未声明DB默认 | 适配器非敏感白名单参数；模型能力版本的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `display_name` | VARCHAR(255) | 否 | 未声明DB默认 | 用户可见模型名称，保留模型目录.model_name；能力/版本另有稳定编码 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `model_version_id` |
| `uk_model_version_e84c128` | UK | `scope_key, provider_code, model_code, version_tag` |
| `idx_model_version_ef7b146` | IX | `scope_key, status` |
| `idx_model_version_e9d527e` | IX | `provider_account_ref` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_ai_model_version_rel247` / REL-247 | `provider_account_ref` → [ai_provider_account](ai.md#ai_provider_account).`provider_account_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[ai_provider_call](ai.md#ai_provider_call)（REL-248，`fk_ai_provider_call_rel248`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- 目录允许global/tenant，FK存在不代表可选用；provider_account凭据范围/供应商匹配另查受控策略。pricing以单位/币种/版本固定。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_outbox_event"></a>

## ai_outbox_event — 可靠发件箱（ai 实例）

**表含义**：业务同事务记录工作派发或跨模块事件，分别交Celery Redis Broker（内层签名V3）或本地目标Inbox处理器。

**逻辑定义**：DBT-071；**所属模块**：ai；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行714）；**字段数**：24。

**生命周期**：至少一次，发出未确认可重投，显式租约和死信。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`event_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `event_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可靠发件箱主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `aggregate_type` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务聚合类型；可靠发件箱的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `aggregate_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域业务聚合标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `aggregate_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 业务聚合版本；可靠发件箱的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `event_type` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 事件类型；可靠发件箱的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `schema_version` | INT UNSIGNED | 否 | 未声明DB默认 | 协议schema版本；可靠发件箱的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `destination` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 投递目标路由；可靠发件箱的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `payload` | JSON | 否 | 未声明DB默认 | 版本化事件载荷；可靠发件箱的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, sending, sent, dead | IX组成列 |
| `available_at` | DATETIME(6) | 否 | 未声明DB默认 | 可投递时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `attempts` | INT UNSIGNED | 否 | 未声明DB默认 | 投递或处理尝试次数；可靠发件箱的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `delivery_lease_token` | CHAR(36) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | Outbox当前投递租约随机令牌，确认/续租需匹配当前令牌 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `lease_until` | DATETIME(6) | 是 | NULL | 租约截止时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `sent_at` | DATETIME(6) | 是 | NULL | 投递确认时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `last_error` | VARCHAR(512) | 是 | NULL | 脱敏最近错误；可靠发件箱的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `scope_kind` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 范围类别；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：tenant, platform | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受认证上下文产生的技术信封范围键platform或tenant:<id>；平台事件不伪造客户tenant | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `event_id` |
| `idx_ai_outbox_event_6105863` | IX | `tenant_id, library_id, created_at, event_id` |
| `uk_ai_outbox_event_b76c6d7` | UK | `scope_key, aggregate_type, aggregate_id, aggregate_revision, event_type` |
| `idx_ai_outbox_event_566d541` | IX | `status, available_at, event_id` |
| `idx_ai_outbox_event_d9a78ec` | IX | `status, lease_until` |
| `idx_ai_outbox_event_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-128 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-129 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-130 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-359 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |

### 应用规则与保留边界

- 业务与事件同事务；Redis发送成功但DB确认失败允许重投，消费者幂等，不宣称exactly-once。
- scope_kind=platform仅允许受控目录/身份事件；scope_key非空，global目录变更不伪造租户。多目的fan-out由受控destination路由/消息规范执行，不能自行重复写同一业务事件绕唯一键。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- conversation实例中本表由私有父run/受控根关联限定；事件/重试/死信/审计不得公开问题答案或含正文的异常，SSE读前授权父run和会话。跨域事件仅传ID/状态/费用等最小证据，不广播聊天delta。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_prompt_version"></a>

## ai_prompt_version — 提示词版本

**表含义**：受审模板、输入输出schema及模板hash。

**逻辑定义**：DBT-059；**所属模块**：ai；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行114）；**字段数**：14。

**生命周期**：平台/租户目录隔离，模型不能覆盖模板。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`prompt_version_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `prompt_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 提示词版本主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK |
| `catalog_scope` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目录作用域global或tenant，平台目录只有平台服务身份可写 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `owner_tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 租户私有目录的所有者；global必须NULL，tenant必须非空 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目录归一范围键platform或tenant:<id>；与catalog_scope/owner_tenant_id一致，避免NULL唯一键漏洞 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `prompt_key` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 提示词模板业务键；提示词版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `version_tag` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 不可变版本标签；提示词版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `template_ref` | VARCHAR(1024) | 否 | 未声明DB默认 | 受审模板对象引用；提示词版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `template_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `input_schema` | JSON | 否 | 未声明DB默认 | 模板输入JSON schema；提示词版本的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `output_schema_ref` | VARCHAR(255) | 否 | 未声明DB默认 | 结构化输出schema引用；提示词版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：draft, active, retired | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `prompt_version_id` |
| `uk_prompt_version_1fa8bc4` | UK | `scope_key, prompt_key, version_tag` |
| `idx_prompt_version_ef7b146` | IX | `scope_key, status` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[ai_provider_call](ai.md#ai_provider_call)（REL-249，`fk_ai_provider_call_rel249`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- 受审模板hash与发布物匹配，input_schema/output_schema_ref用于不可信输入输出边界；不让模型修改模板。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_provider_account"></a>

## ai_provider_account — 模型供应商凭据元数据

**表含义**：供应商账号到Secret/回调验证器的受控映射。

**逻辑定义**：DBT-060；**所属模块**：ai；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行135）；**字段数**：15。

**生命周期**：凭据轮换，数据库只存引用与key_id。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`provider_account_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `provider_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 模型供应商凭据元数据主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `catalog_scope` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 模型或策略目录作用域；模型供应商凭据元数据的业务字段 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `owner_tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 私有目录所有租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目录归一范围键platform或tenant:<id>；与catalog_scope/owner_tenant_id一致，避免NULL唯一键漏洞 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `provider_code` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商编码；模型供应商凭据元数据的业务字段 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `display_name` | VARCHAR(255) | 否 | 未声明DB默认 | 显示名称；模型供应商凭据元数据的业务字段 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `credential_ref` | VARCHAR(255) | 否 | 未声明DB默认 | 供应商凭据的Secret引用；模型供应商凭据元数据的业务字段 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `callback_verifier_ref` | VARCHAR(255) | 否 | 未声明DB默认 | 回调验签材料的Secret引用；模型供应商凭据元数据的业务字段 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `key_id` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 加密或签名密钥版本；模型供应商凭据元数据的业务字段 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `region_policy` | JSON | 否 | 未声明DB默认 | 允许的数据地域与出口策略；模型供应商凭据元数据的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；应用显式写入；规则：允许值：active, disabled, revoked | — |
| `rotated_at` | DATETIME(6) | 是 | NULL | 凭据轮换时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号，初始1；乐观锁比较旧值并递增；不可变记录不覆盖载荷 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `provider_account_id` |
| `uk_provider_account_e857aa1` | UK | `provider_account_id, provider_code` |
| `uk_provider_account_2163438` | UK | `scope_key, provider_code, provider_account_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[ai_model_version](ai.md#ai_model_version)（REL-247，`fk_ai_model_version_rel247`）；[ai_provider_call](ai.md#ai_provider_call)（REL-250，`fk_ai_provider_call_rel250`）；[ai_provider_callback](ai.md#ai_provider_callback)（REL-252，`fk_ai_provider_callback_rel252`）；[ai_provider_cost_entry](ai.md#ai_provider_cost_entry)（REL-259，`fk_ai_provider_cost_entry_rel259`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- 只存Secret/verifier引用、版本与允许地域，不存API key明文；回调路由映射到此账号而非相信请求体中的账号/tenant。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_provider_call"></a>

## ai_provider_call — 供应商叶子调用

**表含义**：父域run/步骤的唯一外部调用、结果和真实费用。

**逻辑定义**：DBT-061；**所属模块**：ai；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行188）；**字段数**：37。

**生命周期**：unknown保留占用并查单，非第二父业务run。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`call_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `call_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商叶子调用主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `caller_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 发起调用或命令的可信服务；供应商叶子调用的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `parent_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 发起模块的父业务运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `parent_step_key` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 父业务步骤编码；供应商叶子调用的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `logical_call_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 一次业务意图的稳定调用键；供应商叶子调用的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `model_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `prompt_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 提示词版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `request_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `external_task_id` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 供应商异步任务标识；供应商叶子调用的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `status` | VARCHAR(24) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：prepared, submitted, running, succeeded, failed, unknown, cancel_requested, cancelled | IX组成列 |
| `budget_reservation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商费用预约标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `usage` | JSON | 是 | 未声明DB默认 | 供应商原始用量结构；供应商叶子调用的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：NULL；规则：本表规则及关联约束 | — |
| `estimated_cost` | DECIMAL(18,6) | 是 | NULL | 预计供应商费用；供应商叶子调用的业务字段；精确十进制金额，币种由currency或pricing_currency说明 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `actual_cost` | DECIMAL(18,6) | 是 | NULL | 确认费用流水汇总投影；供应商叶子调用的业务字段；精确十进制金额，币种由currency或pricing_currency说明 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `cost_status` | VARCHAR(16) | 否 | 未声明DB默认 | 费用确认状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：estimated, confirmed, unknown | — |
| `currency` | CHAR(3) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | ISO币种编码；供应商叶子调用的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `result_ref` | VARCHAR(1024) | 是 | NULL | 结果受控引用；供应商叶子调用的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `deadline_at` | DATETIME(6) | 否 | 未声明DB默认 | 执行截止时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `provider_account_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | AI网关供应商账号元数据标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `provider_code` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商编码；供应商叶子调用的业务字段 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `parent_lease_epoch` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 请求发起方的有效租约版本；外呼准入校验签名能力令牌及到期 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `parent_input_hash` | BINARY(32) | 否 | 未声明DB默认 | 父run本次固定输入hash，审批/步骤/调用绑定相同业务意图 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `parent_token_limit` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 本次调用的剩余token准入上限，适配器必须落实输出限制 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `parent_cost_limit` | DECIMAL(18,6) | 否 | 未声明DB默认 | 本次调用剩余现金费用准入上限，与currency一致 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `capability_expires_at` | DATETIME(6) | 否 | 未声明DB默认 | 调用能力到期，不晚于签发时父租约截止；不得记录原始能力token | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `active_parent_slot` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 生成列：调用未终结或费用unknown时取parent_run_id，否则NULL；单run只允许一个外部模型调用在途 | 赋值：NULL；规则：本表规则及关联约束 | UK组成列 |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |
| `scope_snapshot` | JSON | 是 | 未声明DB默认 | JS-17：接受时固定node/祖先ID路径、语义profile版本/hash、schema版本、tree/authz版本和来源；不被当前树改写 | 赋值：NULL；规则：有库上下文必须完整；仅该列允许NULL且无库合法调用时可NULL；执行副作用仍复核当前权限/许可，快照不授予权限 | — |
| `access_scope` | VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | workspace为原共享业务；account_private必须绑定当前唯一owner/会话 | 赋值：无；由可信应用显式写入；规则：允许值：workspace, account_private | — |
| `private_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 私有任务唯一可见用户；workspace时必须NULL | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `conversation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 私有任务来源会话；account_private时非空，workspace时NULL | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `call_id` |
| `uk_provider_call_b96ea00` | UK | `tenant_id, call_id` |
| `idx_provider_call_3ec995e` | IX | `tenant_id, library_id, created_at, call_id` |
| `uk_provider_call_a0f067c` | UK | `tenant_id, caller_service, parent_run_id, logical_call_key` |
| `idx_provider_call_2faef4d` | IX | `status, deadline_at` |
| `idx_provider_call_85119ac` | IX | `tenant_id, created_at` |
| `idx_provider_call_1213bca` | IX | `model_version_id` |
| `idx_provider_call_cb9ff9b` | IX | `prompt_version_id` |
| `idx_provider_call_bacce76` | IX | `provider_account_ref, provider_code` |
| `uk_provider_call_081e80b` | UK | `tenant_id, call_id, currency` |
| `idx_provider_call_e624b02` | IX | `provider_account_ref, external_task_id` |
| `uk_provider_call_active_parent` | UK | `tenant_id, caller_service, active_parent_slot` |
| `idx_provider_call_922354d` | IX | `tenant_id, library_id, business_node_id` |
| `idx_provider_call_8bf142b` | IX | `tenant_id, private_account_id, conversation_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_ai_provider_call_rel248` / REL-248 | `model_version_id` → [ai_model_version](ai.md#ai_model_version).`model_version_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_ai_provider_call_rel249` / REL-249 | `prompt_version_id` → [ai_prompt_version](ai.md#ai_prompt_version).`prompt_version_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_ai_provider_call_rel250` / REL-250 | `provider_account_ref, provider_code` → [ai_provider_account](ai.md#ai_provider_account).`provider_account_id, provider_code` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[ai_budget_reservation](ai.md#ai_budget_reservation)（REL-254，`fk_ai_budget_reservation_rel254`）；[ai_provider_callback](ai.md#ai_provider_callback)（REL-251，`fk_ai_provider_callback_rel251`）；[ai_provider_cost_entry](ai.md#ai_provider_cost_entry)（REL-256，`fk_ai_provider_cost_entry_rel256`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-150 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-151 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-152 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-255 | `budget_reservation_id` → [ai_budget_reservation](ai.md#ai_budget_reservation).`budget_reservation_id` | 1:1 |
| REL-365 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-412 | `private_account_id` → [account_account](account.md#account_account).`account_id` | N:1 |

### 应用规则与保留边界

- 仅budget_reservation.call_id到provider_call建物理FK；反向budget_reservation_id为同UoW维护的逻辑反指针，避免MySQL即时双NOT NULL循环外键无法初始化。call与预约同事务创建后才允许外呼。
- actual_cost为provider_cost_entry按币种汇总的受控投影；补差仅追加流水并更新预算，不覆盖已确认费用历史。
- active_parent_slot在prepared/submitted/running/unknown/cancel_requested，或cost_status=unknown时非空；终态且费用已确认才释放。稳定logical_call_key不包含attempt/lease编号，Worker重试同业务意图先查原call。
- 外呼前验证父域签发的最小能力、parent_lease_epoch/输入hash/到期、允许模型与剩余预算，续租不使旧token无限延长。已被供应商接收的请求无法靠租约撤销，必须保留查单与真实费用。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- access_scope=account_private当且仅当private_account_id/conversation_id均非空；conversation域只允许account_private；原共享业务显式workspace。
- 通用任务列表/详情/SSE/结果/后台仅依据父run授权：私有内容只给匹配customer account，管理端只返回脱敏状态/耗时/费用，不返回输入输出引用或正文。
- 私有范围加入能力令牌/规范hash/检查点namespace；调用结果与回调不能改变owner，ai模块按受信执行上下文及可信父run核验。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_provider_callback"></a>

## ai_provider_callback — 供应商回调

**表含义**：按已验证供应商账号/事件去重、单调状态应用。

**逻辑定义**：DBT-062；**所属模块**：ai；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行270）；**字段数**：17。

**生命周期**：验签/时间窗/重放与实际调用关联。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`callback_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `callback_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商回调主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 由已关联call得到的租户；已验证但待关联回调为NULL，不相信回调自报tenant | 赋值：NULL；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `provider_code` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商编码；供应商回调的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `provider_event_id` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商事件标识；供应商回调的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `provider_account_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | AI网关供应商账号元数据标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `call_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 已核对供应商账号的provider_call；orphaned期间NULL，应用到业务状态前必须关联 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `payload_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范载荷SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `signature_verified` | TINYINT(1) | 否 | 未声明DB默认 | 是否通过验签；供应商回调的业务字段 | 赋值：无；由应用显式写入；规则：只能0或1 | — |
| `provider_occurred_at` | DATETIME(6) | 是 | NULL | 供应商事件发生时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `received_at` | DATETIME(6) | 否 | 未声明DB默认 | 回调接收时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：received, applied, duplicate, rejected, orphaned | — |
| `result_ref` | VARCHAR(1024) | 是 | NULL | 结果受控引用；供应商回调的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `verification_method` | VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可信来源验证方式：signature或authenticated_poll；不能将未验签回调伪装为轮询 | 赋值：无；应用显式写入；规则：允许值：signature, authenticated_poll | — |
| `verified` | TINYINT(1) | 否 | 未声明DB默认 | 来源是否已通过受控验证；签名方法还必须signature_verified=1 | 赋值：无；应用显式写入；规则：只能0或1 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `callback_id` |
| `uk_provider_callback_81ecaac` | UK | `provider_code, provider_account_ref, provider_event_id` |
| `idx_provider_callback_00f7178` | IX | `call_id, received_at` |
| `idx_provider_callback_b96ea00` | IX | `tenant_id, call_id` |
| `idx_provider_callback_bacce76` | IX | `provider_account_ref, provider_code` |
| `uk_provider_callback_94ec6f1` | UK | `tenant_id, callback_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_ai_provider_callback_rel251` / REL-251 | `tenant_id, call_id` → [ai_provider_call](ai.md#ai_provider_call).`tenant_id, call_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_ai_provider_callback_rel252` / REL-252 | `provider_account_ref, provider_code` → [ai_provider_account](ai.md#ai_provider_account).`provider_account_id, provider_code` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[ai_provider_cost_entry](ai.md#ai_provider_cost_entry)（REL-260，`fk_ai_provider_cost_entry_rel260`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-153 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |

### 应用规则与保留边界

- 未知关联仅在来源已受控验证后留orphaned，tenant/call均NULL；关联后两者都非空且账号匹配。未验证请求拒绝并写脱敏security_audit，不分发给客户。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_provider_cost_entry"></a>

## ai_provider_cost_entry — 供应商费用流水

**表含义**：已确认实际费用及后续差额的不可变流水，预算与call.actual_cost为其受控投影。

**逻辑定义**：DBT-063；**所属模块**：ai；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行299）；**字段数**：18。

**生命周期**：仅追加charge/refund/adjustment；未知不记成0费用，不能删除流水修预算。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`cost_entry_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `cost_entry_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商费用流水主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `call_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | AI网关provider_call叶子调用标识，不是父业务run | 赋值：无；应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `budget_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商费用预算账户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `budget_reservation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 供应商费用预约标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `entry_kind` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 费用流水类型；具体允许值见本行枚举规则 | 赋值：无；应用显式写入；规则：允许值：charge, refund, adjustment | — |
| `amount_delta` | DECIMAL(18,6) | 否 | 未声明DB默认 | 本笔确认费用变化，DECIMAL18,6+currency；charge为正/refund为负，adjustment可正负；原始小数和计价证据留pricing/usage快照 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `currency` | CHAR(3) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | ISO币种编码；供应商费用流水的业务字段 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `provider_account_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | AI网关供应商账号元数据标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `provider_charge_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商账号内的已验证费用行去重键；无原生行号时由已验证事件ID+行序号+schema派生，不接受客户端自报 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `provider_callback_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 已验签供应商回调标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `pricing_snapshot` | JSON | 否 | 未声明DB默认 | 本次计价单位和价格快照；供应商费用流水的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `usage_snapshot` | JSON | 否 | 未声明DB默认 | 本次结算用量证据；供应商费用流水的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `occurred_at` | DATETIME(6) | 否 | 未声明DB默认 | 业务事件发生时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号，初始1；乐观锁比较旧值并递增；不可变记录不覆盖载荷 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `cost_entry_id` |
| `uk_provider_cost_entry_8cf026a` | UK | `tenant_id, cost_entry_id` |
| `idx_provider_cost_entry_081e80b` | IX | `tenant_id, call_id, currency` |
| `idx_provider_cost_entry_f4a0280` | IX | `tenant_id, budget_account_id, currency` |
| `idx_provider_cost_entry_766921a` | IX | `tenant_id, budget_reservation_id` |
| `idx_provider_cost_entry_e9d527e` | IX | `provider_account_ref` |
| `idx_provider_cost_entry_383f9dd` | IX | `tenant_id, provider_callback_ref` |
| `uk_provider_cost_entry_edcad8c` | UK | `tenant_id, command_id` |
| `uk_provider_cost_entry_5fc3a1c` | UK | `provider_account_ref, provider_charge_key` |
| `idx_provider_cost_entry_56810cf` | IX | `tenant_id, budget_account_id, occurred_at, cost_entry_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_ai_provider_cost_entry_rel256` / REL-256 | `tenant_id, call_id, currency` → [ai_provider_call](ai.md#ai_provider_call).`tenant_id, call_id, currency` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_ai_provider_cost_entry_rel257` / REL-257 | `tenant_id, budget_account_id, currency` → [ai_budget_account](ai.md#ai_budget_account).`tenant_id, budget_account_id, currency` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_ai_provider_cost_entry_rel258` / REL-258 | `tenant_id, budget_reservation_id` → [ai_budget_reservation](ai.md#ai_budget_reservation).`tenant_id, budget_reservation_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_ai_provider_cost_entry_rel259` / REL-259 | `provider_account_ref` → [ai_provider_account](ai.md#ai_provider_account).`provider_account_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_ai_provider_cost_entry_rel260` / REL-260 | `tenant_id, provider_callback_ref` → [ai_provider_callback](ai.md#ai_provider_callback).`tenant_id, callback_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-175 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |

### 应用规则与保留边界

- UNIQUE(tenant,command)及provider_account/provider_charge_key防重复；仅已验证费用可入账，未知保持unknown/预约不制造0元账单。
- 费用流水插入、预算spent/reserved变化、call.actual_cost投影在ai本域事务提交；补差追加新行，不覆盖旧行。
- currency与call/budget复合FK一致；原始计价小数和费用证据保留，DECIMAL18,6是否覆盖最小收费单位须供应商PoC，舍入政策未确认不能部署。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="ai_workflow_definition"></a>

## ai_workflow_definition — 工作流版本

**表含义**：受审镜像/图定义、状态和检查点格式版本。

**逻辑定义**：DBT-064；**所属模块**：ai；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行336）；**字段数**：15。

**生命周期**：不存任意可执行Python/用户脚本。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`workflow_version_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `workflow_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 工作流版本主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK |
| `catalog_scope` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目录作用域global或tenant，平台目录只有平台服务身份可写 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `owner_tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 租户私有目录的所有者；global必须NULL，tenant必须非空 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目录归一范围键platform或tenant:<id>；与catalog_scope/owner_tenant_id一致，避免NULL唯一键漏洞 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `workflow_key` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 工作流业务键；工作流版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `version_tag` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 不可变版本标签；工作流版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `pipeline_spec_ref` | VARCHAR(1024) | 否 | 未声明DB默认 | 受审工作流定义引用；工作流版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `pipeline_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `state_schema_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 显式pipeline步骤输入输出schema版本；由已提交step恢复 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `resume_format` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域step恢复格式pipeline-resume.v1；不使用Redis Graph或第三方图检查点 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `policy_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 策略版本；工作流版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：draft, active, retired | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `workflow_version_id` |
| `uk_workflow_definition_3dac640` | UK | `scope_key, workflow_key, version_tag` |
| `idx_workflow_definition_ef7b146` | IX | `scope_key, status` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- 图定义由受审发布物提供，不直接执行数据库中的任意代码；本域resume_format升级需混版本兼容/排空。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。
