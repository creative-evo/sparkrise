# insight模块数据库字典

日期：2027-01-01。用途：指标导入、同步、观测与分析报告。本模块24张激活表，505列。返回[数据库入口](../README.md)；[完整关系说明](../RELATIONSHIPS.md)。

本文件是冻结DDL的阅读投影；类型/NULL/默认/键来自SQL，业务规则来自字段设计源，应用规则不冒充数据库CHECK。无真实数据库连接或生产验收。字段中的JS编号与通用规则见[字段约定](../FIELD-CONVENTIONS.md)。

## 表目录

- [insight_alert_record：本域告警状态（insight 实例）](#insight_alert_record)
- [insight_audit_record：领域审核记录（insight 实例）](#insight_audit_record)
- [insight_configuration_binding：受控配置生效绑定及版本守卫（insight 实例）](#insight_configuration_binding)
- [insight_configuration_version：受控配置文档版本（insight 实例）](#insight_configuration_version)
- [insight_data_import：指标文件导入](#insight_data_import)
- [insight_dead_letter：本域死信（insight 实例）](#insight_dead_letter)
- [insight_event：客户产品埋点](#insight_event)
- [insight_idempotency_record：命令幂等记录（insight 实例）](#insight_idempotency_record)
- [insight_import_row_error：导入行错误](#insight_import_row_error)
- [insight_inbox_receipt：消费去重回执（insight 实例）](#insight_inbox_receipt)
- [insight_iteration_suggestion：迭代建议](#insight_iteration_suggestion)
- [insight_market_budget：市场硬预算](#insight_market_budget)
- [insight_market_call：市场供应商出站调用](#insight_market_call)
- [insight_market_evidence：市场证据](#insight_market_evidence)
- [insight_market_query：市场查询](#insight_market_query)
- [insight_metric_observation：指标观测明细](#insight_metric_observation)
- [insight_outbox_event：可靠发件箱（insight 实例）](#insight_outbox_event)
- [insight_report：分析报告](#insight_report)
- [insight_sync_task：指标同步任务](#insight_sync_task)
- [insight_workflow_approval：人工审批（insight 实例）](#insight_workflow_approval)
- [insight_workflow_attempt：执行尝试（insight 实例）](#insight_workflow_attempt)
- [insight_workflow_event：运行事件（insight 实例）](#insight_workflow_event)
- [insight_workflow_run：业务工作流运行（insight 实例）](#insight_workflow_run)
- [insight_workflow_step：已提交阶段（insight 实例）](#insight_workflow_step)

<a id="insight_alert_record"></a>

## insight_alert_record — 本域告警状态（insight 实例）

**表含义**：告警去重、送达/恢复与次数，非业务成功真值。

**逻辑定义**：DBT-066；**所属模块**：insight；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1357）；**字段数**：24。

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
| `idx_insight_alert_record_8b7ca94` | IX | `tenant_id, library_id, created_at, alert_id` |
| `uk_insight_alert_record_396d228` | UK | `scope_key, dedup_key` |
| `idx_insight_alert_record_eb06752` | IX | `status, delivery_status, last_seen_at` |
| `idx_insight_alert_record_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="insight_audit_record"></a>

## insight_audit_record — 领域审核记录（insight 实例）

**表含义**：本域内容审核/规则决策和模型证据，非安全审计总表。

**逻辑定义**：DBT-067；**所属模块**：insight；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行1236）；**字段数**：21。

**生命周期**：版本化追加，只描述该域拥有的业务对象。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`audit_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `audit_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 领域审核记录主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `target_type` | VARCHAR(512) | 否 | 未声明DB默认 | 目标对象类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：script, generate_task, artifact, export | — |
| `target_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 带target_type的目标业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `modality` | VARCHAR(512) | 否 | 未声明DB默认 | 审核模态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：text, image, audio | — |
| `result` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 审核判定；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pass, reject, unknown | — |
| `violations` | JSON | 否 | 未声明DB默认 | 违反的规则证据列表；领域审核记录的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `compliance_score` | DECIMAL(6,3) | 是 | NULL | 审核评分；领域审核记录的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `target_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 目标业务版本；领域审核记录的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `workflow_run_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 审核关联运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `rule_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 审核规则版本；领域审核记录的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `model_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `evidence_ref` | VARCHAR(1024) | 是 | NULL | 不可变审核/回执证据的受控对象引用，不是永久下载URL | 赋值：NULL；规则：本表规则及关联约束 | — |
| `decision_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `trace_id` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 链路追踪标识；领域审核记录的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `audit_id` |
| `uk_insight_audit_record_7ec3118` | UK | `tenant_id, audit_id` |
| `idx_insight_audit_record_464b435` | IX | `tenant_id, library_id, created_at, audit_id` |
| `idx_insight_audit_record_ce93a67` | IX | `tenant_id, workflow_run_ref` |
| `idx_insight_audit_record_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_audit_record_rel299` / REL-299 | `tenant_id, workflow_run_ref` → [insight_workflow_run](insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-166 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-167 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-168 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-282 | `model_version_id` → [ai_model_version](ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-369 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- 领域内容审核与security_audit不同；target_type/id/revision有稳定解释，unknown/降级不能记成审核通过。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- conversation实例中本表由私有父run/受控根关联限定；事件/重试/死信/审计不得公开问题答案或含正文的异常，SSE读前授权父run和会话。跨域事件仅传ID/状态/费用等最小证据，不广播聊天delta。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_configuration_binding"></a>

## insight_configuration_binding — 受控配置生效绑定及版本守卫（insight 实例）

**表含义**：每owner/key/scope一行，锁定分配草稿序号与当前活动版本。

**逻辑定义**：DBT-088；**所属模块**：insight；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1419）；**字段数**：16。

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
| `idx_insight_configuration_binding_e161724` | IX | `owner_code, config_key, scope_key` |
| `uk_insight_configuration_binding_e161724` | UK | `owner_code, config_key, scope_key` |
| `idx_insight_configuration_binding_3e31b71` | IX | `owner_code, config_key, scope_key, active_version_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_configuration_binding_rel394` / REL-394 | `owner_code, config_key, scope_key, active_version_id` → [insight_configuration_version](insight.md#insight_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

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


<a id="insight_configuration_version"></a>

## insight_configuration_version — 受控配置文档版本（insight 实例）

**表含义**：仅承载无既有专属实体的配置项，不复制价格/模型/Prompt/业务树真值。

**逻辑定义**：DBT-087；**所属模块**：insight；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1390）；**字段数**：21。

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
| `idx_insight_configuration_version_e161724` | IX | `owner_code, config_key, scope_key` |
| `uk_insight_configuration_version_106c04f` | UK | `owner_code, config_key, scope_key, version_no` |
| `uk_insight_configuration_version_263ea5c` | UK | `owner_code, config_key, scope_key, config_version_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[insight_configuration_binding](insight.md#insight_configuration_binding)（REL-394，`fk_insight_configuration_binding_rel394`）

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


<a id="insight_data_import"></a>

## insight_data_import — 指标文件导入

**表含义**：来源文件/批次/hash/schema/处理统计。

**逻辑定义**：DBT-046；**所属模块**：insight；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行253）；**字段数**：24。

**生命周期**：重复文件有幂等，错误行不含敏感原文。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`import_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `import_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 指标文件导入主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列 |
| `file_key` | VARCHAR(1024) | 否 | 未声明DB默认 | 稳定对象键投影；指标文件导入的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `format` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 文件格式；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：csv, xlsx | — |
| `status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'parsing' | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：'parsing'；规则：允许值：parsing, success, failed | — |
| `row_count` | BIGINT | 否 | 0 | 文件行数；指标文件导入的业务字段 | 赋值：0；规则：本表规则及关联约束 | — |
| `error_msg` | VARCHAR(512) | 是 | '' | 脱敏错误摘要；指标文件导入的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 对象存储清单标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `import_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `schema_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 协议schema版本；指标文件导入的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `source_platform` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源平台；指标文件导入的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `source_account_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 来源平台账号资源标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `caliber_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 指标口径版本；指标文件导入的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `workflow_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `last_run_version` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 已同步的运行状态版本；指标文件导入的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `success_rows` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 成功处理行数；指标文件导入的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `error_rows` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 错误行数；指标文件导入的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `import_id` |
| `uk_data_import_6aa88ea` | UK | `tenant_id, import_id` |
| `idx_data_import_b571800` | IX | `tenant_id, library_id, created_at, import_id` |
| `idx_data_import_9acb10f` | IX | `tenant_id, workflow_run_id` |
| `uk_data_import_edcad8c` | UK | `tenant_id, command_id` |
| `idx_data_import_ffb4d8f` | IX | `tenant_id, library_id, import_hash` |
| `idx_data_import_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_data_import_rel291` / REL-291 | `tenant_id, workflow_run_id` → [insight_workflow_run](insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[insight_import_row_error](insight.md#insight_import_row_error)（REL-237，`fk_insight_import_row_error_rel237`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-080 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-081 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-082 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-236 | `source_account_ref` → [distribution_platform_account](distribution.md#distribution_platform_account).`pa_id` | N:1 |
| REL-345 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- import_hash识别文件内容，command标记一次导入意图；同文件再次授权重导应显式确认模式，不能一概“hash相同就成功”。
- success_rows/error_rows非负且与实际处理记录对账；不能把部分失败报全成功。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_dead_letter"></a>

## insight_dead_letter — 本域死信（insight 实例）

**表含义**：投递/任务失败后的安全重放证据与审批命令。

**逻辑定义**：DBT-068；**所属模块**：insight；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1444）；**字段数**：27。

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
| `idx_insight_dead_letter_03c2356` | IX | `tenant_id, library_id, created_at, dead_id` |
| `uk_insight_dead_letter_412e759` | UK | `scope_key, source_service, consumer_name, source_message_id` |
| `idx_insight_dead_letter_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="insight_event"></a>

## insight_event — 客户产品埋点

**表含义**：脱敏的用户行为事件与来源去重标识。

**逻辑定义**：DBT-047；**所属模块**：insight；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行288）；**字段数**：16。

**生命周期**：与执行/安全事件分开，按隐私保留期清理。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`event_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `event_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 客户产品埋点主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列 |
| `account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 登录账号标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `event_type` | VARCHAR(512) | 否 | 未声明DB默认 | 事件类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：plan_generate, item_confirm, generate_task, local_regen, publish_task, report_apply, viral_rewrite | — |
| `payload` | JSON | 否 | 未声明DB默认 | 版本化事件载荷；客户产品埋点的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `schema_version` | INT UNSIGNED | 否 | 未声明DB默认 | 协议schema版本；客户产品埋点的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `session_hash` | BINARY(32) | 是 | NULL | 会话伪名化HMAC-SHA256结果，密钥只在Secret管理并按策略轮换；不是匿名化保证，仍执行隐私保留/访问控制 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `occurred_at` | DATETIME(6) | 否 | 未声明DB默认 | 业务事件发生时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `source_event_id` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源侧事件标识；客户产品埋点的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `payload_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范载荷SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `event_id` |
| `uk_event_e60d2ad` | UK | `tenant_id, event_id` |
| `idx_event_6105863` | IX | `tenant_id, library_id, created_at, event_id` |
| `uk_event_44069e8` | UK | `tenant_id, source_event_id` |
| `idx_event_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-092 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-093 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-094 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-349 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- source_event_id由SDK产生满足合同的唯一ID；同ID不同payload_hash拒绝。payload只采白名单，不能存原token、完整私有草稿或签名URL。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_idempotency_record"></a>

## insight_idempotency_record — 命令幂等记录（insight 实例）

**表含义**：请求hash与结果/unknown，防API重试重复副作用。

**逻辑定义**：DBT-069；**所属模块**：insight；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1479）；**字段数**：18。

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
| `uk_insight_idempotency_record_a7ba3e7` | UK | `scope_key, caller_service, operation, key_hash` |
| `idx_insight_idempotency_record_d9a78ec` | IX | `status, lease_until` |
| `idx_insight_idempotency_record_2d21d1c` | IX | `expires_at` |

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


<a id="insight_import_row_error"></a>

## insight_import_row_error — 导入行错误

**表含义**：行列级安全错误摘要与原行hash。

**逻辑定义**：DBT-048；**所属模块**：insight；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行313）；**字段数**：15。

**生命周期**：整行错误用*，修正重导保留来源批次。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`row_error_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `row_error_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 导入行错误主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列 |
| `import_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 指标导入批次data_import标识 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `row_no` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 来源文件行号；导入行错误的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `column_name` | VARCHAR(128) | 否 | '*' | 错误列名或整行标记；导入行错误的业务字段 | 赋值：'*'；规则：本表规则及关联约束 | UK组成列 |
| `error_code` | VARCHAR(64) | 否 | 未声明DB默认 | 标准错误码；导入行错误的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `safe_detail` | VARCHAR(1024) | 否 | 未声明DB默认 | 脱敏错误说明；导入行错误的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `source_row_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：open, corrected, ignored | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `row_error_id` |
| `uk_import_row_error_01a7e21` | UK | `tenant_id, row_error_id` |
| `idx_import_row_error_547c6da` | IX | `tenant_id, library_id, created_at, row_error_id` |
| `uk_import_row_error_207f804` | UK | `tenant_id, import_id, row_no, column_name, error_code` |
| `idx_import_row_error_f0a54be` | IX | `import_id, status` |
| `idx_import_row_error_6aa88ea` | IX | `tenant_id, import_id` |
| `idx_import_row_error_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_import_row_error_rel237` / REL-237 | `tenant_id, import_id` → [insight_data_import](insight.md#insight_data_import).`tenant_id, import_id` | [ddl-DB-04.sql](../ddl-DB-04.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-162 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-163 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-164 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-368 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- row_no为含表头约定后的实际源行号，column_name=*表示整行错误，唯一键不依赖NULL；safe_detail无客户原行敏感内容。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_inbox_receipt"></a>

## insight_inbox_receipt — 消费去重回执（insight 实例）

**表含义**：本域消费事件与业务改动同事务去重。

**逻辑定义**：DBT-070；**所属模块**：insight；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1505）；**字段数**：14。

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
| `uk_insight_inbox_receipt_7899add` | UK | `scope_key, source_service, consumer_name, event_id` |
| `idx_insight_inbox_receipt_04554ae` | IX | `status, created_at` |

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


<a id="insight_iteration_suggestion"></a>

## insight_iteration_suggestion — 迭代建议

**表含义**：报告修订生成的建议和跨域采纳命令。

**逻辑定义**：DBT-049；**所属模块**：insight；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行411）；**字段数**：19。

**生命周期**：不能直接改plan库，采纳回执对账。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`suggestion_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `suggestion_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 迭代建议主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列 |
| `report_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 分析报告标识；参见本表关系/跨域引用约束 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `feature_json` | JSON | 否 | 未声明DB默认 | 提取的内容特征；迭代建议的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `suggestion` | LONGTEXT | 否 | 未声明DB默认 | 建议正文；迭代建议的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `applied` | TINYINT(1) | 否 | 0 | 是否已采纳的受控查询投影；迭代建议的业务字段 | 赋值：0；规则：只能0或1 | — |
| `applied_at` | DATETIME(6) | 是 | NULL | 建议采纳时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `applied_plan_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 已采纳到的规划域plan_id，跨服务逻辑引用 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `source_report_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 来源报告修订号；迭代建议的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `strategy_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 生成建议的策略版本；迭代建议的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `apply_command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 建议采纳命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, applying, applied, rejected, failed, unknown | — |
| `target_plan_revision` | BIGINT UNSIGNED | 是 | NULL | 采纳目标规划版本；迭代建议的业务字段 | 赋值：NULL；规则：非负；业务序号/版本从1开始 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `suggestion_id` |
| `uk_iteration_suggestion_ded10ae` | UK | `tenant_id, suggestion_id` |
| `idx_iteration_suggestion_a7479ef` | IX | `tenant_id, library_id, created_at, suggestion_id` |
| `idx_iteration_suggestion_0d3b94f` | IX | `tenant_id, report_id` |
| `idx_iteration_suggestion_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_iteration_suggestion_rel238` / REL-238 | `tenant_id, report_id` → [insight_report](insight.md#insight_report).`tenant_id, report_id` | [ddl-DB-04.sql](../ddl-DB-04.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-089 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-090 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-091 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-239 | `applied_plan_id` → [plan_plan](plan.md#plan_plan).`plan_id` | N:1 |
| REL-348 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- apply_command幂等跨域命令，plan应用后回执写applied_plan_id/target_plan_revision；超时unknown先查命令结果。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_market_budget"></a>

## insight_market_budget — 市场硬预算

**表含义**：租户+用途+UTC自然日的硬预算原子行（上限/已预占/已用），并发预占与结算的锁与CAS锚点。W0新增定义，不生成DDL/迁移。

**逻辑定义**：DBT-098；**所属模块**：insight；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行678）；**字段数**：10。

**生命周期**：按window_date自然行；实际超估仍记真实积分并停止新预占；预算行不删除，保留对账。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`budget_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列 |
| `budget_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 市场硬预算行主键 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `purpose` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 查询用途 | 赋值：无；由应用显式写入；规则：允许值：discovery, benchmark, assistant（monitor留W6，本期不建） | UK组成列 |
| `window_date` | DATE | 否 | 未声明DB默认 | 预算窗口日（UTC 自然日） | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `limit_credits` | DECIMAL(18,6) | 否 | 0 | 当日硬预算（供应商积分） | 赋值：无；由受控配置写入；规则：非负；本表规则及关联约束 | — |
| `reserved_credits` | DECIMAL(18,6) | 否 | 0 | 已预占未结算 | 赋值：0.000000；规则：非负；本表规则及关联约束 | — |
| `used_credits` | DECIMAL(18,6) | 否 | 0 | 已结算已用 | 赋值：0.000000；规则：非负；本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `budget_id` |
| `uk_market_budget` | UK | `tenant_id, purpose, window_date` |
| `uk_market_budget_tenant_id` | UK | `tenant_id, budget_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[insight_market_query](insight.md#insight_market_query)（REL-439，`fk_insight_market_query_rel439`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-451 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |

### 应用规则与保留边界

- 硬预算按租户+用途+UTC自然日唯一原子行，不按workspace拆分（避免一租户多行绕过上限）；workspace/library/node维度仅记录在query/call/evidence。usage=reserved_credits+used_credits，新预占须满足 usage+本轮预占上限<=limit_credits。
- 预占：与query/call(planned)同一UoW执行条件更新 UPDATE ... SET reserved_credits=reserved_credits+:max, revision=revision+1 WHERE tenant_id=:t AND budget_id=:b AND reserved_credits+used_credits+:max<=limit_credits；影响0行即409 E0005 MARKET_BUDGET_EXHAUSTED，不建query/call、不调用供应商；禁止先读后写无锁判断，重试按revision CAS。
- 结算：回执确认计费时同UoW CAS扣reserved_credits并加used_credits（条件reserved_credits>=:settled）；确定失败且上游未计费（param_error/permission/malformed/rate_limit/credits_exhausted）才释放reserved_credits；unknown/timeout/未确认50000保持reserved不释放、不重发、不续发，待人工核对后按原call结算或释放。
- 实际超估仍按真实积分结算写入used_credits，可能超过limit_credits；此时停止新预占并告警，不用CHECK拒绝真实记账。DDL CHECK只约束 limit_credits>=0 AND reserved_credits>=0 AND used_credits>=0。
- 预算数值（总试点上限、单租户/日、单query最多1次execute等）由受控配置与W0批准确定，不写死在表结构；收紧limit_credits只影响后续预占，不回改已发生费用与已有query/call。
- 供应商积分不是客户点数/现金：本表只记provider_credits，不进account_points/billing_record/cash_entry，也不进ai_provider_cost_entry（D3）；对账差异保留mismatch与脱敏证据，不自动调账。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_market_call"></a>

## insight_market_call — 市场供应商出站调用

**表含义**：每次对外部供应商的出站调用一行：脱敏回执摘要、错误分类、供应商积分与对账状态。W0新增定义，不生成DDL/迁移。

**逻辑定义**：DBT-096；**所属模块**：insight；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行618）；**字段数**：19。

**生命周期**：与query受理同UoW创建（planned）；回执/分类/费用按revision CAS更新；载荷与回执摘要不覆盖已确认事实，unknown保留预占待核对。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`call_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务节点ID | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；子记录从权威父对象继承，不能独立改归属 | — |
| `call_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 市场供应商出站调用主键 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `query_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属市场查询（同模块引用 insight_market_query） | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `attempt` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 出站尝试序号 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `endpoint` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商端点/能力名 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `request_digest` | BINARY(32) | 否 | 未声明DB默认 | 请求参数规范摘要 SHA256 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `sent_at` | DATETIME(6) | 是 | NULL | 发出时间，UTC | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `receipt_digest` | BINARY(32) | 是 | NULL | 脱敏回执摘要 SHA256 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `response_sha256` | BINARY(32) | 是 | NULL | 响应体 SHA256（不存原响应） | 赋值：NULL；规则：本表规则及关联约束 | — |
| `classification` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'unknown' | ok/no_result_confirmed/param_error/permission/timeout/rate_limit/credits_exhausted/malformed/unknown | 赋值：'unknown'；规则：允许值：ok, no_result_confirmed, param_error, permission, timeout, rate_limit, credits_exhausted, malformed, unknown | — |
| `cost_credits` | DECIMAL(18,6) | 是 | NULL | 本次调用供应商积分（十进制） | 赋值：NULL；规则：本表规则及关联约束 | — |
| `cost_status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'unknown' | estimated/settled/unknown/frozen/released | 赋值：'unknown'；规则：允许值：estimated, settled, unknown, released | — |
| `reconcile_state` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'pending' | planned/sent/pending/done | 赋值：'pending'；规则：允许值：pending, matched, mismatch | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `call_id` |
| `uk_market_call` | UK | `tenant_id, call_id` |
| `uk_market_call_query_attempt` | UK | `tenant_id, query_id, attempt` |
| `idx_market_call_query` | IX | `tenant_id, query_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_market_call_rel444` / REL-444 | `tenant_id, query_id` → [insight_market_query](insight.md#insight_market_query).`tenant_id, query_id` | [ddl-DB-04.sql](../ddl-DB-04.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[insight_market_evidence](insight.md#insight_market_evidence)（REL-450，`fk_insight_market_evidence_rel450`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-440 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-441 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-442 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-443 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- 每次出站调用一行：与query同UoW创建（classification='unknown'、cost_status='unknown'、reconcile_state='pending'），提交后才允许外呼；sent_at记录派发授权时刻，落库即视为已可能外呼，进程崩溃/超时/失联按unknown保留预占、不自动重试、不重发。
- 唯一(tenant_id, query_id, attempt)保证同查询每次出站仅一行；同一次出站的投递重试/重放只读原call或查单，不新建attempt；只读session/permission查询按实际调用分别记录，异步提交成功计1次、轮询沿原task_id不新建付费execute。
- classification按代码error_classifier同一枚举：ok, no_result_confirmed, param_error, permission, timeout, rate_limit, credits_exhausted, malformed, unknown。仅当(api, code=50000, msg命中已登记"无结果"模板, data.data为空数组/空对象, call_session存在)才记no_result_confirmed；白名单初始为空，未经供应商确认或批准小额实测前50000一律unknown。timeout归未知；未确认不写空缓存、不自动重试、不续发后续付费步骤，保留脱敏回执人工核对。
- cost_credits为供应商积分（单位provider_credits），不是客户点数/现金、不进ai成本；cost_status：unknown（初始或结果未知，保持预占）、estimated（按端点登记上限估算未结算）、settled（remaining_ai_score_decimal差值明确一致才结算；受同账号并发影响不一致保持unknown）、released（确定失败且上游未计费，释放预占）。实际超估仍记录真实积分并停止新预占。
- reconcile_state：pending/matched/mismatch；matched只表示已与回执/剩余积分/预算核对一致，不改写已发生的供应商计费事实；mismatch保留脱敏证据人工处理，不自动调账。
- receipt_digest/response_sha256只存摘要，不存原始响应JSON整包、原始msg、Authorization/会话原值；回执/分类/费用仅受权worker按revision CAS更新，客户端不可写。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_market_evidence"></a>

## insight_market_evidence — 市场证据

**表含义**：按许可与口径暂存的受限市场证据快照（MarketContent/MarketMetrics白名单）；不是可任意检索的内容库。W0新增定义，不生成DDL/迁移。

**逻辑定义**：DBT-097；**所属模块**：insight；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行645）；**字段数**：22。

**生命周期**：按去重键复用；许可到期或撤权后隐藏/失效，不删原call对账证据；不建DBT-099～（content/creator/metric_snapshot）。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`evidence_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列 |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务节点ID | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；子记录从权威父对象继承，不能独立改归属 | — |
| `evidence_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 市场证据主键 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `query_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属市场查询 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `call_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 来源调用 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `platform` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 平台编码 | 赋值：无；由应用显式写入；规则：平台编码注册表；不同平台不得直接合并排名 | UK组成列 |
| `provider` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商编码 | 赋值：无；由应用显式写入；规则：同作品不同供应商不重复算两条样本 | UK组成列 |
| `content_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 平台稳定作品 ID（字符串） | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `content_type` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'video' | 内容类型 | 赋值：无；由应用显式写入；规则：首期允许值：video；image_text/live仅预留语义，未支持前拒绝 | — |
| `metrics` | JSON | 否 | 未声明DB默认 | MarketMetrics 白名单投影 | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `observed_at` | DATETIME(6) | 否 | 未声明DB默认 | 观测时间，UTC | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | UK组成列 |
| `window_start` | DATETIME(6) | 否 | 未声明DB默认 | 统计窗口起点，UTC | 赋值：无DB默认；应用写UTC时间；规则：开始必须早于结束；边界定义见本表规则 | UK组成列 |
| `window_end` | DATETIME(6) | 否 | 未声明DB默认 | 统计窗口终点，UTC | 赋值：无DB默认；应用写UTC时间；规则：开始必须早于结束；边界定义见本表规则 | UK组成列 |
| `caliber_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 指标口径版本 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `provider_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | '' | 供应商适配器版本 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `license_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | '' | 许可版本 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `expires_at` | DATETIME(6) | 是 | NULL | 证据有效期截止，UTC | 赋值：无DB默认；由许可策略写入UTC时间；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `evidence_id` |
| `uk_market_evidence` | UK | `tenant_id, evidence_id` |
| `uk_market_evidence_dedup` | UK | `tenant_id, platform, provider, content_id, window_start, window_end, caliber_version, observed_at` |
| `idx_market_evidence_query` | IX | `tenant_id, query_id` |
| `idx_market_evidence_scope` | IX | `tenant_id, library_id, created_at, evidence_id` |
| `idx_market_evidence_call` | IX | `tenant_id, call_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_market_evidence_rel449` / REL-449 | `tenant_id, query_id` → [insight_market_query](insight.md#insight_market_query).`tenant_id, query_id` | [ddl-DB-04.sql](../ddl-DB-04.sql)：建表内 |
| `fk_insight_market_evidence_rel450` / REL-450 | `tenant_id, call_id` → [insight_market_call](insight.md#insight_market_call).`tenant_id, call_id` | [ddl-DB-04.sql](../ddl-DB-04.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-445 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-446 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-447 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-448 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- 证据是按许可缓存的受限快照，不是可任意查询的内容库；DBT-099～（market_content/creator/metric_snapshot）本期不建，仅当许可持久化且检索确有需要再评估（62 §3.2）。证据只作报告/仿写引用，不写IN-04自有观测。
- 去重键(tenant_id, platform, provider, content_id, window_start, window_end, caliber_version, observed_at)：重复返回复用原evidence_id，不重复插行；同作品不同供应商不重复算两条样本，未验证映射不得合并。去重键不含library_id，同租户复用只保留首次query/call/scope归属；跨库引用须在当前scope经许可复核，不得仅凭evidence_id跨库读取。
- metrics为market-metrics.v1有界白名单JSON："未提供"→null显示"—"，真实0显示0；区间字符串/指数不参与加减乘除或环比，缺失不补0，估算不冒充实测；阅读/播放/曝光不自动合并。不含评论/评论人/画像/弹幕/带货商品/销售额/销量区间。
- expires_at到期后结果不可读（隐藏或仅显示许可允许摘要并标失效），不得再作为报告或仿写证据；撤权/删除同规则隐藏；许可到期清理不删除原call对账证据。
- content_id按平台稳定字符串保存；仅供应商内部ID时先按provider隔离并验证映射，未验证不得合并或绑定作品；不存原始响应JSON、原始游标、鉴权串与会话原值。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_market_query"></a>

## insight_market_query — 市场查询

**表含义**：外部市场查询的受理、确认与状态；查询结果只落本域调用/证据，不写IN-04自有观测。W0新增定义，不生成DDL/迁移。

**逻辑定义**：DBT-095；**所属模块**：insight；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行574）；**字段数**：30。

**生命周期**：受理与确认状态按CAS推进；参数/报价/许可快照留存，到期隐藏结果并停止复用；原查询不因结果过期删除。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`query_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列 |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；子记录从权威父对象继承，不能独立改归属 | IX组成列 |
| `query_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 市场查询主键；由应用生成稳定不透明ID | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 幂等业务命令标识（入口Idempotency-Key绑定） | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `actor_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 发起查询的本人账号 | 赋值：无；由可信身份显式写入；规则：本表规则及关联约束 | IX组成列 |
| `purpose` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 查询用途：discovery, benchmark, assistant | 赋值：无；由应用显式写入；规则：允许值：discovery, benchmark, assistant（monitor留W6，本期不落库） | IX组成列 |
| `platform` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 外部内容平台编码；首期仅douyin | 赋值：无；由应用显式写入；规则：平台编码注册表；首期仅douyin，不接受任意值 | IX组成列 |
| `provider` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 市场数据供应商编码；由服务端路由选定 | 赋值：无；由应用显式写入；规则：首期仅chanmama；客户端/模型不可指定供应商或地址 | — |
| `capability` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 市场能力编码 | 赋值：无；由应用显式写入；规则：允许值：search_content, get_content, get_ranking（首期启用）；get_transcript, get_creator, list_creator_contents关闭，不落新查询 | — |
| `kind` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'content_search' | 查询种类：content_search, content_detail, benchmark_cohort | 赋值：'content_search'；规则：本表规则及关联约束 | — |
| `request_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范化请求参数SHA256 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `params_snapshot` | JSON | 否 | 未声明DB默认 | 规范化请求参数快照（不含密钥/URL） | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `provider_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | '' | 路由选定的供应商适配器版本 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `session_ref` | VARCHAR(255) | 是 | NULL | 供应商会话的受控加密或哈希引用，不存session_id原值 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `cursor_ref` | VARCHAR(1024) | 是 | NULL | 下一页游标的受控引用 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'accepted' | accepted, running, succeeded, partial, failed, unknown, awaiting_confirmation, expired | 赋值：'accepted'；规则：允许值：accepted, running, succeeded, partial, failed, unknown, awaiting_confirmation, expired | — |
| `attempt` | BIGINT UNSIGNED | 否 | 0 | 已派发出站尝试序号 | 赋值：0；规则：非负；业务序号/版本从1开始 | — |
| `quote_ref` | JSON | 否 | 未声明DB默认 | 报价与确认快照（quote版本、预估积分、bill_to、confirmed） | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `budget_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 预占的硬预算行标识（同模块引用insight_market_budget.budget_id） | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `result_items` | JSON | 是 | NULL | 市场内容安全投影（MarketContent 列表） | 赋值：NULL；规则：本表规则及关联约束 | — |
| `result_warnings` | JSON | 是 | NULL | 安全警告（WarningCode 枚举） | 赋值：NULL；规则：本表规则及关联约束 | — |
| `session_summary` | JSON | 是 | NULL | 供应商 session 提醒摘要（不含 session_id） | 赋值：NULL；规则：本表规则及关联约束 | — |
| `cost_summary` | JSON | 是 | NULL | 成本摘要（estimated/settled/unknown/frozen） | 赋值：NULL；规则：本表规则及关联约束 | — |
| `as_of` | DATETIME(6) | 是 | NULL | 结果数据截至时间 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `expires_at` | DATETIME(6) | 是 | NULL | 结果/游标可读截止，UTC | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `query_id` |
| `uk_market_query` | UK | `tenant_id, query_id` |
| `uk_market_query_command` | UK | `tenant_id, command_id` |
| `idx_market_query_budget` | IX | `tenant_id, budget_ref` |
| `idx_market_query_fingerprint` | IX | `tenant_id, actor_account_id, purpose, platform, request_hash` |
| `idx_market_query_scope` | IX | `tenant_id, library_id, created_at, query_id` |
| `idx_market_query_node` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_market_query_rel439` / REL-439 | `tenant_id, budget_ref` → [insight_market_budget](insight.md#insight_market_budget).`tenant_id, budget_id` | [ddl-DB-04.sql](../ddl-DB-04.sql)：批内延迟ALTER |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[insight_market_call](insight.md#insight_market_call)（REL-444，`fk_insight_market_call_rel444`）；[insight_market_evidence](insight.md#insight_market_evidence)（REL-449，`fk_insight_market_evidence_rel449`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-434 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-435 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-436 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-437 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-438 | `actor_account_id` → [account_account](account.md#account_account).`account_id` | N:1 |

### 应用规则与保留边界

- 受理前置：租户/平台/purpose/能力白名单、当前scope与许可、注册filters/sort schema、quote且confirmed、硬预算预占齐备，才同UoW写query+call(planned)+Outbox；外呼不在请求内。关闭/未授权/预算耗尽/会话待确认不建query（503 E0011 MARKET_DISABLED、403 E0003 MARKET_NOT_AUTHORIZED、409 E0005 MARKET_BUDGET_EXHAUSTED/MARKET_SESSION_CONFIRMATION_REQUIRED、409 E0009 MARKET_QUOTE_STALE）。
- 幂等以(tenant_id, command_id)为准：同键同request_hash回原query（不重复外呼/不重复预占），同键异hash 409 E0010；同scope/actor/purpose/platform/request_hash指纹仅作合并/告警，不阻断过期后合法重查。幂等回执过期清理不删除仍unknown/未对账的query。
- status仅受控命令CAS推进：accepted→running→succeeded/partial/failed；发送后失联或未登记50000一律unknown（不写空结果、不自动重试、不续发后续付费步骤，保留脱敏回执人工核对）；回执data.call_session.notify=true立即置awaiting_confirmation并停新查询，仅下一次POST带session_acknowledge=true+新quote+confirmed=true才沿原会话继续；到期/撤权/删除置expired并隐藏结果。取消只阻止新调用，已发出仍按原call对账。
- session_ref不存X-CMM-Session-Id原值（仅受控加密或哈希引用），原值只在worker内存使用，不写日志/队列/Broker/全局缓存；cursor_ref不含供应商原始游标；params_snapshot不含私聊原文/评论/画像/密钥。
- budget_ref指向insight_market_budget行；预占/结算CAS在同一UoW完成，unknown保持预占不自动释放、不重发。切换供应商/路由须重新报价确认；已发出未知只能按原call核对，禁止换供应商重发。
- 本表只记录外部市场查询与证据引用，不是IN-04自有观测、不是IN-05报告、不写account点数账本；供应商积分成本记于insight_market_call/预算，不进ai成本、不折客户点数（D3）。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_metric_observation"></a>

## insight_metric_observation — 指标观测明细

**表含义**：按平台/账号/内容/窗口/来源/口径区分的原始计数。

**逻辑定义**：DBT-050；**所属模块**：insight；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行340）；**字段数**：28。

**生命周期**：同hash去重，修正保留批次，不重复累加快照。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`observation_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `observation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 指标观测明细主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列 |
| `content_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 规划域日历内容条目标识，不是成片ID；跨服务时为逻辑引用 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `platform` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 外部内容平台编码；指标观测明细的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `platform_account_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 分发域平台授权账号资源标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `data_source` | VARCHAR(24) | 否 | 未声明DB默认 | 自然或广告数据来源；指标观测明细的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `metric_date` | DATE | 否 | 未声明DB默认 | 指标所属统计日期；指标观测明细的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `window_start` | DATETIME(6) | 否 | 未声明DB默认 | 统计窗口起点；指标观测明细的业务字段 | 赋值：无DB默认；应用写UTC时间；规则：开始必须早于结束；边界定义见本表规则 | UK组成列 |
| `window_end` | DATETIME(6) | 否 | 未声明DB默认 | 统计窗口终点；指标观测明细的业务字段 | 赋值：无DB默认；应用写UTC时间；规则：开始必须早于结束；边界定义见本表规则 | UK组成列 |
| `caliber_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 指标口径版本；指标观测明细的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `source_batch_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | source_batch_type=import时对应data_import.import_id，sync时对应sync_task.sync_id；两者均为insight本域对象 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `counts` | JSON | 否 | 未声明DB默认 | 白名单原始计数；指标观测明细的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `spend` | DECIMAL(18,6) | 是 | NULL | 广告花费；指标观测明细的业务字段；精确十进制金额，币种由currency或pricing_currency说明 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `revenue` | DECIMAL(18,6) | 是 | NULL | 可归因收入；指标观测明细的业务字段；精确十进制金额，币种由currency或pricing_currency说明 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `currency` | CHAR(3) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | ISO币种编码；指标观测明细的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `source_row_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `public_metrics` | JSON | 否 | 未声明DB默认 | 经授权脱敏的指标扩展；指标观测明细的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `source_batch_type` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源批次类别import/sync，决定source_batch_id引用哪张表 | 赋值：无；应用显式写入；规则：允许值：import, sync | — |
| `legacy_metric_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 旧metric.metric_id兼容映射；新观测可为空，查询接口按映射返回稳定ID；预留导入映射，新站不填也不作为授权或业务主键 | 赋值：NULL；规则：本表规则及关联约束 | UK组成列 |
| `observed_at` | DATETIME(6) | 否 | 未声明DB默认 | 本次来源采集/同步确认的UTC时刻，区别于统计窗口和业务入库created_at | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `caliber_snapshot` | JSON | 否 | 未声明DB默认 | 指标来源口径快照：快照/增量、窗口、平台时区、计数单位和币种规则，不能只存一个无法解释的版本标签 | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |
| `scope_snapshot` | JSON | 否 | 未声明DB默认 | JS-17：接受时固定node/祖先ID路径、语义profile版本/hash、schema版本、tree/authz版本和来源；不被当前树改写 | 赋值：无；由应用显式写入；规则：有库上下文必须完整；仅该列允许NULL且无库合法调用时可NULL；执行副作用仍复核当前权限/许可，快照不授予权限 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `observation_id` |
| `uk_metric_observation_0b921a5` | UK | `tenant_id, observation_id` |
| `idx_metric_observation_5eacc9c` | IX | `tenant_id, library_id, created_at, observation_id` |
| `uk_metric_observation_a61ca6e` | UK | `tenant_id, platform, platform_account_ref, content_id, metric_date, window_start, window_end, data_source, caliber_version` |
| `idx_metric_observation_19df2ad` | IX | `tenant_id, library_id, metric_date` |
| `uk_metric_observation_legacy` | UK | `tenant_id, legacy_metric_id` |
| `idx_metric_observation_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-159 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-160 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-161 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-235 | `platform_account_ref` → [distribution_platform_account](distribution.md#distribution_platform_account).`pa_id` | N:1 |
| REL-240 | `content_id` → [plan_content_item](plan.md#plan_content_item).`content_id` | N:1 |
| REL-367 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- 唯一范围包含平台账号/内容/日期/起止窗口/自然广告来源/口径；同hash去重，不同hash显式更正并保留来源批次文件/审计。
- counts为非负原始计数，CTR/CPA/ROI由确定性公式计算；分母0返回未定义/NULL。历史metric只是兼容读模型，不是第二份可写真值。
- source_batch_type决定import_id/sync_id校验分支；报告固定data_snapshot，后续补数不覆写已生成报告证据。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- increment是同语义窗口投影的原子累加，必须source_event_id；mode固定在caliber_snapshot，snapshot/increment不可混同一口径。持久行幂等与本投影/audit/Outbox同UoW，事件同ID异内容拒绝，不能把窗口唯一键当每事件唯一键。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_outbox_event"></a>

## insight_outbox_event — 可靠发件箱（insight 实例）

**表含义**：业务同事务记录工作派发或跨模块事件，分别交Celery Redis Broker（内层签名V3）或本地目标Inbox处理器。

**逻辑定义**：DBT-071；**所属模块**：insight；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1526）；**字段数**：24。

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
| `idx_insight_outbox_event_6105863` | IX | `tenant_id, library_id, created_at, event_id` |
| `uk_insight_outbox_event_b76c6d7` | UK | `scope_key, aggregate_type, aggregate_id, aggregate_revision, event_type` |
| `idx_insight_outbox_event_566d541` | IX | `status, available_at, event_id` |
| `idx_insight_outbox_event_d9a78ec` | IX | `status, lease_until` |
| `idx_insight_outbox_event_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="insight_report"></a>

## insight_report — 分析报告

**表含义**：确定性指标证据、快照与AI解释版本。

**逻辑定义**：DBT-051；**所属模块**：insight；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行379）；**字段数**：23。

**生命周期**：数据不足明确标记，报告不作为计费真值。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`report_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `report_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 分析报告主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列 |
| `report_type` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 报告类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：content_performance, account_diagnosis, competitor_analysis, trend_forecast, attribution, custom, industry_benchmark（W0 统一：前6值与31/代码一致，industry_benchmark 为新增行业对标） | — |
| `target_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 带target_type的目标业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `conclusion` | LONGTEXT | 是 | 未声明DB默认 | 分析结论；分析报告的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `evidence` | JSON | 否 | 未声明DB默认 | 分析证据结构；分析报告的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `detail` | JSON | 否 | 未声明DB默认 | 结构化详情；分析报告的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `model_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `model_snapshot` | JSON | 否 | 未声明DB默认 | 使用时模型能力快照；分析报告的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `data_snapshot` | JSON | 否 | 未声明DB默认 | 分析时固定数据快照；分析报告的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `data_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `prompt_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 提示词版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `workflow_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 工作流定义版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `result_schema_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 报告结果schema版本；分析报告的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `evidence_status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 证据充足性；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：sufficient, insufficient, invalid, partial（W0 增 partial：部分证据可用但未完整覆盖） | — |
| `workflow_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `last_run_version` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 已同步的运行状态版本；分析报告的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `report_id` |
| `uk_report_0d3b94f` | UK | `tenant_id, report_id` |
| `idx_report_b8e5e4e` | IX | `tenant_id, library_id, created_at, report_id` |
| `idx_report_9acb10f` | IX | `tenant_id, workflow_run_id` |
| `idx_report_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_report_rel293` / REL-293 | `tenant_id, workflow_run_id` → [insight_workflow_run](insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[insight_iteration_suggestion](insight.md#insight_iteration_suggestion)（REL-238，`fk_insight_iteration_suggestion_rel238`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-086 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-087 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-088 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-272 | `model_version_id` → [ai_model_version](ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-273 | `prompt_version_id` → [ai_prompt_version](ai.md#ai_prompt_version).`prompt_version_id` | N:1 |
| REL-274 | `workflow_version_id` → [ai_workflow_definition](ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-347 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- data_hash固定报告证据；evidence_status=insufficient时不编造效果结论。模型解释不是确定性指标或财务账本真值。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- 报告预检无授权数据或不满足注册report_type最小证据时拒绝生成，不建付费run/预约/LLM调用。wire sufficient映射本列sufficient，insufficient_evidence映射insufficient，partial映射partial；验证非法映射invalid但不得成功交付。insufficient时conclusion=NULL/空且无增长/建议结论；partial时不冒称完整结论，须在detail.evidence/sample_summary列明缺失范围与limitations；未达交付标准按账本真实释放或全额退款。
- report_type 以31 IN-05_post/代码6值为基线并增 industry_benchmark（W0）：行业对标请求须带 cohort_ref（31 IN-05_post 请求扩展），target_ids 限本人有权作品/指标1..20，不得写入 IN-04 自有观察、不得在请求内触发市场外呼；证据不足返回409 E0005 不建付费run（03:379 既有规则沿用）。
- industry_benchmark 的 cohort_ref 与 sample_summary{n_works,n_authors,window,source_label,limitations[]} 写入 data_snapshot/detail 受控JSON（不新增物理列；随版本化报告schema登记，schema 版本 32）；JSON 不含评论/画像/弹幕/密钥/签名URL，样本不足或选择偏差不得外推行业分位。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_sync_task"></a>

## insight_sync_task — 指标同步任务

**表含义**：平台账号/窗口/游标和本域run投影。

**逻辑定义**：DBT-052；**所属模块**：insight；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行440）；**字段数**：20。

**生命周期**：授权过期停新同步，重复窗口按口径去重。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`sync_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `sync_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 指标同步任务主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列 |
| `platform` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 外部内容平台编码；指标同步任务的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `sync_type` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 同步来源类别；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：natural, ad, manual | — |
| `status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'running' | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：'running'；规则：允许值：running, success, failed, compensating | — |
| `attempts` | BIGINT | 否 | 0 | 投递或处理尝试次数；指标同步任务的业务字段 | 赋值：0；规则：本表规则及关联约束 | — |
| `error_code` | VARCHAR(512) | 是 | '' | 标准错误码；指标同步任务的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `workflow_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `last_run_version` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 已同步的运行状态版本；指标同步任务的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `platform_account_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 分发域平台授权账号资源标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `cursor_ref` | VARCHAR(1024) | 是 | NULL | 同步游标的受控引用；指标同步任务的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `window_start` | DATETIME(6) | 否 | 未声明DB默认 | 统计窗口起点；指标同步任务的业务字段 | 赋值：无DB默认；应用写UTC时间；规则：开始必须早于结束；边界定义见本表规则 | — |
| `window_end` | DATETIME(6) | 否 | 未声明DB默认 | 统计窗口终点；指标同步任务的业务字段 | 赋值：无DB默认；应用写UTC时间；规则：开始必须早于结束；边界定义见本表规则 | — |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `sync_id` |
| `uk_sync_task_86f769b` | UK | `tenant_id, sync_id` |
| `idx_sync_task_ea456ad` | IX | `tenant_id, library_id, created_at, sync_id` |
| `idx_sync_task_9acb10f` | IX | `tenant_id, workflow_run_id` |
| `uk_sync_task_edcad8c` | UK | `tenant_id, command_id` |
| `idx_sync_task_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_sync_task_rel292` / REL-292 | `tenant_id, workflow_run_id` → [insight_workflow_run](insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-083 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-084 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-085 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-234 | `platform_account_ref` → [distribution_platform_account](distribution.md#distribution_platform_account).`pa_id` | N:1 |
| REL-346 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- 统计窗口UTC、原平台口径可追溯；重复页/窗口用来源去重，不重加快照。账户撤权由distribution事件/调用复核。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_workflow_approval"></a>

## insight_workflow_approval — 人工审批（insight 实例）

**表含义**：输入hash/修订绑定的高风险动作批准。

**逻辑定义**：DBT-072；**所属模块**：insight；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行1267）；**字段数**：18。

**生命周期**：输入变更后旧批准失效，超时不能自动批准。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`approval_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `approval_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 人工审批主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `action_key` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 待审批动作编码；人工审批的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `input_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范输入SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `input_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 审批或执行输入版本；人工审批的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `requested_by` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 审批发起账号标识；人工审批的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `decided_by` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 审批决定账号标识；人工审批的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, approved, rejected, expired | IX组成列 |
| `decision_reason` | VARCHAR(1024) | 是 | NULL | 审批理由；人工审批的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `expires_at` | DATETIME(6) | 否 | 未声明DB默认 | 过期时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `decided_at` | DATETIME(6) | 是 | NULL | 审批决定时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `approval_id` |
| `uk_insight_workflow_approval_812c2a9` | UK | `tenant_id, approval_id` |
| `idx_insight_workflow_approval_fa5b92f` | IX | `tenant_id, library_id, created_at, approval_id` |
| `uk_insight_workflow_approval_3f52381` | UK | `tenant_id, run_id, action_key, input_hash` |
| `idx_insight_workflow_approval_16ca453` | IX | `tenant_id, status, expires_at` |
| `idx_insight_workflow_approval_f1bad79` | IX | `tenant_id, run_id` |
| `idx_insight_workflow_approval_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_workflow_approval_rel298` / REL-298 | `tenant_id, run_id` → [insight_workflow_run](insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-125 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-126 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-127 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-358 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |

### 应用规则与保留边界

- 申请绑定input_hash/input_revision与动作，批准/拒绝单次条件更新；实际副作用前再次校验当前授权和输入未改。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_workflow_attempt"></a>

## insight_workflow_attempt — 执行尝试（insight 实例）

**表含义**：每次Worker领取/心跳/终结与epoch证据。

**逻辑定义**：DBT-073；**所属模块**：insight；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行1297）；**字段数**：20。

**生命周期**：新尝试不覆盖旧尝试。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`attempt_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `attempt_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 执行尝试主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `attempt_no` | INT UNSIGNED | 否 | 未声明DB默认 | 执行尝试序号；执行尝试的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `lease_epoch` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 单调租约版本；执行尝试的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `lease_token` | CHAR(36) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 当前执行租约随机令牌，和lease_epoch一起防旧执行者提交 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `worker_id` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | Worker实例标识；执行尝试的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(24) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：running, succeeded, failed, expired, cancelled | IX组成列 |
| `started_at` | DATETIME(6) | 否 | 未声明DB默认 | 尝试开始时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `heartbeat_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近心跳时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `finished_at` | DATETIME(6) | 是 | NULL | 执行完成时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `provider_ref` | JSON | 是 | 未声明DB默认 | 供应商调用引用快照；执行尝试的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：NULL；规则：本表规则及关联约束 | — |
| `error_code` | VARCHAR(32) | 是 | NULL | 标准错误码；执行尝试的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `safe_error` | VARCHAR(1024) | 是 | NULL | 本次尝试失败的脱敏摘要，禁止存完整模型输入/客户原文/token/签名URL | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `attempt_id` |
| `uk_insight_workflow_attempt_7195c3c` | UK | `tenant_id, attempt_id` |
| `idx_insight_workflow_attempt_b4c0e0f` | IX | `tenant_id, library_id, created_at, attempt_id` |
| `uk_insight_workflow_attempt_e1a4f60` | UK | `tenant_id, run_id, attempt_no` |
| `uk_insight_workflow_attempt_84157cb` | UK | `tenant_id, run_id, lease_epoch` |
| `idx_insight_workflow_attempt_f16af33` | IX | `status, heartbeat_at` |
| `idx_insight_workflow_attempt_f1bad79` | IX | `tenant_id, run_id` |
| `idx_insight_workflow_attempt_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_workflow_attempt_rel296` / REL-296 | `tenant_id, run_id` → [insight_workflow_run](insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-119 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-120 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-121 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-356 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |

### 应用规则与保留边界

- attempt_no/lease_epoch按run唯一单调增加；running必须有心跳，完成不删除旧尝试，过期实例再返回不获得副作用权限。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- conversation实例中本表由私有父run/受控根关联限定；事件/重试/死信/审计不得公开问题答案或含正文的异常，SSE读前授权父run和会话。跨域事件仅传ID/状态/费用等最小证据，不广播聊天delta。
- attempt_no只对应一次业务尝试；首次执行/确认业务重试才新增，租约交接/队列重投/技术子任务不新增。恢复在同attempt行CAS更新当前lease_epoch/token/worker/heartbeat，历史所有权变化追加workflow_event，不能同attempt_no重复插行。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_workflow_event"></a>

## insight_workflow_event — 运行事件（insight 实例）

**表含义**：单run递增序列的不可变事件，用于SSE恢复。

**逻辑定义**：DBT-074；**所属模块**：insight；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行1330）；**字段数**：17。

**生命周期**：与状态同事务，不用任务consumer group分摊前端事件。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`event_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `event_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 运行事件主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `seq` | BIGINT UNSIGNED | 否 | 未声明DB默认 | run内递增序号；运行事件的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列；IX组成列 |
| `event_type` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 事件类型；运行事件的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `schema_version` | INT UNSIGNED | 否 | 未声明DB默认 | 协议schema版本；运行事件的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `attempt_no` | INT UNSIGNED | 是 | NULL | 执行尝试序号；运行事件的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `aggregate_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 业务聚合版本；运行事件的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `payload` | JSON | 否 | 未声明DB默认 | 版本化事件载荷；运行事件的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `trace_id` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 链路追踪标识；运行事件的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `occurred_at` | DATETIME(6) | 否 | 未声明DB默认 | 业务事件发生时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `event_id` |
| `uk_insight_workflow_event_e60d2ad` | UK | `tenant_id, event_id` |
| `idx_insight_workflow_event_6105863` | IX | `tenant_id, library_id, created_at, event_id` |
| `uk_insight_workflow_event_65b006d` | UK | `tenant_id, run_id, seq` |
| `idx_insight_workflow_event_65b006d` | IX | `tenant_id, run_id, seq` |
| `idx_insight_workflow_event_7f8671b` | IX | `created_at, event_id` |
| `idx_insight_workflow_event_f1bad79` | IX | `tenant_id, run_id` |
| `idx_insight_workflow_event_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_workflow_event_rel297` / REL-297 | `tenant_id, run_id` → [insight_workflow_run](insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-122 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-123 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-124 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-357 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |

### 应用规则与保留边界

- seq在单run下从1递增，与run状态同事务提交；SSE按cursor补齐，不用任务consumer group分摊给浏览器。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- conversation实例中本表由私有父run/受控根关联限定；事件/重试/死信/审计不得公开问题答案或含正文的异常，SSE读前授权父run和会话。跨域事件仅传ID/状态/费用等最小证据，不广播聊天delta。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_workflow_run"></a>

## insight_workflow_run — 业务工作流运行（insight 实例）

**表含义**：本域任务的状态/租约/输入版本与SSE重放根。

**逻辑定义**：DBT-075；**所属模块**：insight；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行1183）；**字段数**：40。

**生命周期**：单域单写，epoch拒绝旧Worker提交。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`run_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务工作流运行主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `run_type` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务工作流类型；业务工作流运行的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `aggregate_type` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务聚合类型；业务工作流运行的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `aggregate_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域业务聚合标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `aggregate_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 业务聚合版本；业务工作流运行的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `input_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范输入SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `input_ref` | VARCHAR(1024) | 是 | NULL | 输入快照受控引用；业务工作流运行的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `workflow_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 工作流定义版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(32) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：created, awaiting_reservation, queued, running, waiting_approval, retrying, finalizing, succeeded, failed, cancel_requested, cancelled, unknown | IX组成列 |
| `priority` | INT | 否 | 0 | 领取优先级；业务工作流运行的业务字段 | 赋值：0；规则：本表规则及关联约束 | IX组成列 |
| `next_attempt_at` | DATETIME(6) | 否 | 未声明DB默认 | 下次重试时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `deadline_at` | DATETIME(6) | 否 | 未声明DB默认 | 执行截止时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `max_attempts` | SMALLINT UNSIGNED | 否 | 未声明DB默认 | 最大执行尝试次数；业务工作流运行的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `current_attempt_no` | INT UNSIGNED | 否 | 0 | 当前尝试序号；业务工作流运行的业务字段 | 赋值：0；规则：本表规则及关联约束 | — |
| `lease_epoch` | BIGINT UNSIGNED | 否 | 0 | 单调租约版本；业务工作流运行的业务字段 | 赋值：0；规则：非负；业务序号/版本从1开始 | — |
| `lease_token` | CHAR(36) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 当前执行租约随机令牌，和lease_epoch一起防旧执行者提交 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `leased_by` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 当前执行者标识；业务工作流运行的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `lease_until` | DATETIME(6) | 是 | NULL | 租约截止时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `cancel_requested_at` | DATETIME(6) | 是 | NULL | 取消请求时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `last_event_seq` | BIGINT UNSIGNED | 否 | 0 | 最后提交的运行事件序号；业务工作流运行的业务字段 | 赋值：0；规则：非负；业务序号/版本从1开始 | — |
| `error_code` | VARCHAR(32) | 是 | NULL | 标准错误码；业务工作流运行的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `result_ref` | VARCHAR(1024) | 是 | NULL | 结果受控引用；业务工作流运行的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `max_steps` | INT UNSIGNED | 否 | 未声明DB默认 | 受控策略允许的最大已执行阶段数；命中上限停止新阶段 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `max_tokens` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 父run允许的累计模型token上限；只有支持用量统计的适配器可进入此策略 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `consumed_steps` | INT UNSIGNED | 否 | 0 | 本域条件提交的阶段执行计数，和步骤结果同事务增加 | 赋值：0；规则：本表规则及关联约束 | — |
| `consumed_tokens` | BIGINT UNSIGNED | 否 | 0 | 已确认模型用量投影；来自AI事件，未知费用/用量先对账，不猜0 | 赋值：0；规则：本表规则及关联约束 | — |
| `max_cost` | DECIMAL(18,6) | 否 | 未声明DB默认 | 父run供应商现金费用准入上限；不是客户cost_points，实际超估须如实记录并停新调用 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `budget_currency` | CHAR(3) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 父run费用预算币种；所选模型必须可在此币种核算，不隐式汇兑 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |
| `scope_snapshot` | JSON | 否 | 未声明DB默认 | JS-17：接受时固定node/祖先ID路径、语义profile版本/hash、schema版本、tree/authz版本和来源；不被当前树改写 | 赋值：无；由应用显式写入；规则：有库上下文必须完整；无库时写结构化platform/workspace范围，不伪造节点；执行副作用仍复核当前权限/许可，快照不授予权限 | — |
| `access_scope` | VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | workspace为原共享业务；account_private必须绑定当前唯一owner/会话 | 赋值：无；由可信应用显式写入；规则：允许值：workspace, account_private | — |
| `private_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 私有任务唯一可见用户；workspace时必须NULL | 赋值：NULL；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `conversation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 私有任务来源会话；account_private时非空，workspace时NULL | 赋值：NULL；规则：本表规则及关联约束 | UK组成列；IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `run_id` |
| `uk_insight_workflow_run_f1bad79` | UK | `tenant_id, run_id` |
| `idx_insight_workflow_run_5ebea39` | IX | `tenant_id, library_id, created_at, run_id` |
| `uk_insight_workflow_run_edcad8c` | UK | `tenant_id, command_id` |
| `idx_insight_workflow_run_a174557` | IX | `status, next_attempt_at, priority, run_id` |
| `idx_insight_workflow_run_d9a78ec` | IX | `status, lease_until` |
| `idx_insight_workflow_run_922354d` | IX | `tenant_id, library_id, business_node_id` |
| `idx_insight_workflow_run_8bf142b` | IX | `tenant_id, private_account_id, conversation_id` |
| `uk_insight_workflow_run_a64ba88` | UK | `tenant_id, private_account_id, conversation_id, run_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[insight_audit_record](insight.md#insight_audit_record)（REL-299，`fk_insight_audit_record_rel299`）；[insight_workflow_approval](insight.md#insight_workflow_approval)（REL-298，`fk_insight_workflow_approval_rel298`）；[insight_workflow_attempt](insight.md#insight_workflow_attempt)（REL-296，`fk_insight_workflow_attempt_rel296`）；[insight_workflow_event](insight.md#insight_workflow_event)（REL-297，`fk_insight_workflow_event_rel297`）；[insight_workflow_step](insight.md#insight_workflow_step)（REL-295，`fk_insight_workflow_step_rel295`）；[insight_data_import](insight.md#insight_data_import)（REL-291，`fk_insight_data_import_rel291`）；[insight_sync_task](insight.md#insight_sync_task)（REL-292，`fk_insight_sync_task_rel292`）；[insight_report](insight.md#insight_report)（REL-293，`fk_insight_report_rel293`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-113 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-114 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-115 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-278 | `workflow_version_id` → [ai_workflow_definition](ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-354 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-411 | `private_account_id` → [account_account](account.md#account_account).`account_id` | N:1 |

### 应用规则与保留边界

- 业务run是权威；Celery工作队列只投工作引用、跨模块事件可靠本地Inbox，恢复依据已提交step/原call；端口/Celery状态/SQL租约/结果版本不得各成业务真值。
- claim/续租/终结需run/status/lease_epoch/token条件更新；run+step+event序号+Outbox在本域短事务。
- 恢复游标缺失先核provider_call副作用/费用，再读已提交step和固定input_snapshot恢复；不重问模型或新增第三方图检查点。
- MVP模型调用按父run串行，跨run并发；max_steps/max_tokens/deadline/max_cost来自受控策略并冻结。AI调用unknown或费用未明时不启动下一次调用。并行工具/模型fan-out不在本版，启用前需原子run预算设计。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- scope_snapshot固定接受时语义上下文；树移动前阻止/排空受影响活跃引用并登记变更，消费阶段再次校验当前授权和版本，不能用旧路径快照取得新权限。
- access_scope=account_private当且仅当private_account_id/conversation_id均非空；conversation域只允许account_private；原共享业务显式workspace。
- 通用任务列表/详情/SSE/结果/后台仅依据父run授权：私有内容只给匹配customer account，管理端只返回脱敏状态/耗时/费用，不返回输入输出引用或正文。
- 私有范围加入能力令牌/规范hash/检查点namespace；调用结果与回调不能改变owner，ai模块按受信执行上下文及可信父run核验。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="insight_workflow_step"></a>

## insight_workflow_step — 已提交阶段（insight 实例）

**表含义**：步骤精确调用输入快照/hash/版本、结果和供应商调用引用。

**逻辑定义**：DBT-076；**所属模块**：insight；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行1360）；**字段数**：19。

**生命周期**：已提交结果幂等，本域恢复游标丢失可从step恢复。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`step_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `step_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 已提交阶段主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `step_key` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务步骤编码；已提交阶段的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `step_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 步骤实现版本；已提交阶段的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `input_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范输入SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `input_snapshot` | JSON | 是 | 未声明DB默认 | JS-11 CallInputV1：源域持久化的精确模型调用输入，非消息载荷；含敏感文本时仅本人/受限服务可读 | 赋值：NULL；规则：调用AI前必须非空、受注册schema及512KiB UTF-8上限校验并与input_hash一致；封存后不改，非AI步骤可NULL；私聊删除按墓碑清空，不放Broker/事件/日志 | — |
| `status` | VARCHAR(24) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, running, succeeded, failed, skipped, cancelled, unknown | IX组成列 |
| `result_ref` | VARCHAR(1024) | 是 | NULL | 结果受控引用；已提交阶段的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `model_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `provider_call_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | AI网关叶子调用标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `completed_lease_epoch` | BIGINT UNSIGNED | 是 | NULL | 提交步骤结果的租约版本；已提交阶段的业务字段 | 赋值：NULL；规则：非负；业务序号/版本从1开始 | — |
| `error_code` | VARCHAR(32) | 是 | NULL | 标准错误码；已提交阶段的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `step_id` |
| `uk_insight_workflow_step_998f380` | UK | `tenant_id, step_id` |
| `idx_insight_workflow_step_c594c77` | IX | `tenant_id, library_id, created_at, step_id` |
| `uk_insight_workflow_step_69abdda` | UK | `tenant_id, run_id, step_key, step_version, input_hash` |
| `idx_insight_workflow_step_7edf43c` | IX | `run_id, status` |
| `idx_insight_workflow_step_f1bad79` | IX | `tenant_id, run_id` |
| `idx_insight_workflow_step_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_insight_workflow_step_rel295` / REL-295 | `tenant_id, run_id` → [insight_workflow_run](insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-116 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-117 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-118 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-279 | `model_version_id` → [ai_model_version](ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-355 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |

### 应用规则与保留边界

- 步骤唯一键含run/key/version/input_hash；已提交结果不被旧epoch覆写，provider_call为ai域逻辑引用。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- conversation实例中本表由私有父run/受控根关联限定；事件/重试/死信/审计不得公开问题答案或含正文的异常，SSE读前授权父run和会话。跨域事件仅传ID/状态/费用等最小证据，不广播聊天delta。
- AI步骤先在源域事务封存input_snapshot/input_hash/step，再invoke_model；ai-provider仅用固定read_invocation_input端口取同一快照，不能从当前业务表临时重建已接受请求。private快照随会话墓碑清理，只留最小受限账务/幂等证据。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。
