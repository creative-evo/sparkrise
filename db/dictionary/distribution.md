# distribution模块数据库字典

日期：2026-12-15。用途：平台授权、发布、回执与动态凭据。本模块17张激活表，376列。返回[数据库入口](../README.md)；[完整关系说明](../RELATIONSHIPS.md)。

本文件是冻结DDL的阅读投影；类型/NULL/默认/键来自SQL，业务规则来自字段设计源，应用规则不冒充数据库CHECK。无真实数据库连接或生产验收。字段中的JS编号与通用规则见[字段约定](../FIELD-CONVENTIONS.md)。

## 表目录

- [distribution_alert_record：本域告警状态（distribution 实例）](#distribution_alert_record)
- [distribution_audit_record：领域审核记录（distribution 实例）](#distribution_audit_record)
- [distribution_configuration_binding：受控配置生效绑定及版本守卫（distribution 实例）](#distribution_configuration_binding)
- [distribution_configuration_version：受控配置文档版本（distribution 实例）](#distribution_configuration_version)
- [distribution_credential_version：平台动态凭据密文版本](#distribution_credential_version)
- [distribution_dead_letter：本域死信（distribution 实例）](#distribution_dead_letter)
- [distribution_idempotency_record：命令幂等记录（distribution 实例）](#distribution_idempotency_record)
- [distribution_inbox_receipt：消费去重回执（distribution 实例）](#distribution_inbox_receipt)
- [distribution_outbox_event：可靠发件箱（distribution 实例）](#distribution_outbox_event)
- [distribution_platform_account：外部平台账号](#distribution_platform_account)
- [distribution_publish_receipt：平台回执](#distribution_publish_receipt)
- [distribution_publish_task：单平台发布任务](#distribution_publish_task)
- [distribution_workflow_approval：人工审批（distribution 实例）](#distribution_workflow_approval)
- [distribution_workflow_attempt：执行尝试（distribution 实例）](#distribution_workflow_attempt)
- [distribution_workflow_event：运行事件（distribution 实例）](#distribution_workflow_event)
- [distribution_workflow_run：业务工作流运行（distribution 实例）](#distribution_workflow_run)
- [distribution_workflow_step：已提交阶段（distribution 实例）](#distribution_workflow_step)

<a id="distribution_alert_record"></a>

## distribution_alert_record — 本域告警状态（distribution 实例）

**表含义**：告警去重、送达/恢复与次数，非业务成功真值。

**逻辑定义**：DBT-066；**所属模块**：distribution；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1154）；**字段数**：24。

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
| `idx_distribution_alert_record_8b7ca94` | IX | `tenant_id, library_id, created_at, alert_id` |
| `uk_distribution_alert_record_396d228` | UK | `scope_key, dedup_key` |
| `idx_distribution_alert_record_eb06752` | IX | `status, delivery_status, last_seen_at` |
| `idx_distribution_alert_record_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="distribution_audit_record"></a>

## distribution_audit_record — 领域审核记录（distribution 实例）

**表含义**：本域内容审核/规则决策和模型证据，非安全审计总表。

**逻辑定义**：DBT-067；**所属模块**：distribution；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行1026）；**字段数**：21。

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
| `uk_distribution_audit_record_7ec3118` | UK | `tenant_id, audit_id` |
| `idx_distribution_audit_record_464b435` | IX | `tenant_id, library_id, created_at, audit_id` |
| `idx_distribution_audit_record_ce93a67` | IX | `tenant_id, workflow_run_ref` |
| `idx_distribution_audit_record_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_distribution_audit_record_rel299` / REL-299 | `tenant_id, workflow_run_ref` → [distribution_workflow_run](distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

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


<a id="distribution_configuration_binding"></a>

## distribution_configuration_binding — 受控配置生效绑定及版本守卫（distribution 实例）

**表含义**：每owner/key/scope一行，锁定分配草稿序号与当前活动版本。

**逻辑定义**：DBT-088；**所属模块**：distribution；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1216）；**字段数**：16。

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
| `idx_distribution_configuration_binding_e161724` | IX | `owner_code, config_key, scope_key` |
| `uk_distribution_configuration_binding_e161724` | UK | `owner_code, config_key, scope_key` |
| `idx_distribution_configuration_binding_3e31b71` | IX | `owner_code, config_key, scope_key, active_version_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_distribution_configuration_binding_rel394` / REL-394 | `owner_code, config_key, scope_key, active_version_id` → [distribution_configuration_version](distribution.md#distribution_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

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


<a id="distribution_configuration_version"></a>

## distribution_configuration_version — 受控配置文档版本（distribution 实例）

**表含义**：仅承载无既有专属实体的配置项，不复制价格/模型/Prompt/业务树真值。

**逻辑定义**：DBT-087；**所属模块**：distribution；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1187）；**字段数**：21。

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
| `idx_distribution_configuration_version_e161724` | IX | `owner_code, config_key, scope_key` |
| `uk_distribution_configuration_version_106c04f` | UK | `owner_code, config_key, scope_key, version_no` |
| `uk_distribution_configuration_version_263ea5c` | UK | `owner_code, config_key, scope_key, config_version_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[distribution_configuration_binding](distribution.md#distribution_configuration_binding)（REL-394，`fk_distribution_configuration_binding_rel394`）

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


<a id="distribution_credential_version"></a>

## distribution_credential_version — 平台动态凭据密文版本

**表含义**：动态OAuthToken加密持久化；静态DB/Redis/供应商API Key和加密根Key仍只读挂载，不把它们复制到本表或Nacos。

**逻辑定义**：DBT-094；**所属模块**：distribution；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行142）；**字段数**：18。

**生命周期**：密文不可变；元状态可CAS撤销；按当前指针/在途/备份窗口保护，清理不是删除账本或批准。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`secret_version_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `secret_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 密文版本主键，原刷新/重封装意图稳定派生 | 赋值：应用生成；规则：PK | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，不由Token响应自报 | 赋值：可信上下文；规则：LR | UK组成列；FK组成列 |
| `pa_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | distribution平台账号，必须同租户 | 赋值：可信账号；规则：FK | UK组成列；FK组成列 |
| `secret_ref` | VARCHAR(255) | 否 | 未声明DB默认 | cred://distribution/<secret_version_id>；不是URL或明文Token | 赋值：服务器生成；规则：UNIQUE | UK组成列 |
| `key_id` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 只读挂载加密Key版本ID，未来可映射密钥服务版本 | 赋值：本地受审KeyRing；规则：非空 | UK组成列 |
| `cipher_algorithm` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'AES-256-GCM' | 固定成熟AEAD算法，不接受用户算法/实现 | 赋值：'AES-256-GCM'；规则：固定枚举 | — |
| `nonce` | BINARY(12) | 否 | 未声明DB默认 | 每次加密重新生成96bit nonce，禁止同key重用 | 赋值：密码学安全随机；规则：长度12 | UK组成列 |
| `ciphertext` | LONGBLOB | 否 | 未声明DB默认 | 加密后的access/refresh Token及必要供应商字段，包含认证tag | 赋值：成熟AEAD库输出；规则：应用/DDL CHECK OCTET_LENGTH<=65536 | — |
| `aad_hash` | BINARY(32) | 否 | 未声明DB默认 | AAD绑定env/module/tenant/pa/version/ref/schema/key_id，实际AAD可由字段和固定环境重建 | 赋值：规范AAD SHA256；规则：解密前校验 | — |
| `payload_schema` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'platform-token.v1' | 明文结构注册版本，解密仅必要内存中使用 | 赋值：'platform-token.v1'；规则：白名单 | — |
| `access_expires_at` | DATETIME(6) | 是 | NULL | 真实access token到期；未知时adapter按安全规则禁新使用 | 赋值：NULL；规则：UTC | — |
| `refresh_expires_at` | DATETIME(6) | 是 | NULL | 真实refresh到期或供应商明确无此值 | 赋值：NULL；规则：UTC | — |
| `retention_until` | DATETIME(6) | 否 | 未声明DB默认 | 最小凭据保留窗口，仍被账号/在途/恢复引用时禁止物理删除 | 赋值：受审保留策略；规则：UTC | IX组成列 |
| `status` | VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'staged' | 密文已保存/指针提交/已撤销；committed不表示仍是当前指针 | 赋值：'staged'；规则：staged/committed/revoked | IX组成列 |
| `refresh_operation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 一次刷新或本地重封装的稳定意图；重复查原密文，不重发Token请求 | 赋值：原命令ID；规则：UNIQUE tenant/pa/operation | UK组成列 |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 状态CAS版本；nonce/ciphertext/AAD等内容封存后不可改 | 赋值：1；规则：>=1 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 密文版本首次持久化时间 | 赋值：应用UTC；规则：UTC | — |
| `revoked_at` | DATETIME(6) | 是 | NULL | 仅撤销标记时间，不抹原刷新事实 | 赋值：NULL；规则：UTC | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `secret_version_id` |
| `uk_credential_scope` | UK | `tenant_id, secret_version_id` |
| `uk_credential_ref` | UK | `secret_ref` |
| `uk_credential_nonce` | UK | `key_id, nonce` |
| `uk_credential_refresh` | UK | `tenant_id, pa_id, refresh_operation_id` |
| `idx_credential_retention` | IX | `status, retention_until, secret_version_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_distribution_credential_version_rel431` / REL-431 | `tenant_id, pa_id` → [distribution_platform_account](distribution.md#distribution_platform_account).`tenant_id, pa_id` | [ddl-DB-04.sql](../ddl-DB-04.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-432 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |

### 应用规则与保留边界

- 解密用FileSecretPort固定用途KeyRing，不接任意kid/path/URL；payload≤32KiB/schema严格，密文≤64KiB，认证失败拒使用并安全告警，不尝试明文fallback。
- nonce由成熟密码学随机源产生，AEAD库负责加解密；AAD由固定环境＋本行不可变字段规范构造，禁止复制到其他tenant/账号/环境解密。Key不入DB/Nacos/日志，hash不是加密替代。key_id与真实新Key材料一一对应，禁止换ID复用同Key绕nonce唯一约束；随机冲突只在原Token尚在RAM时重生成nonce/重加密，不为此重发供应商refresh。
- 同operation先查原密文/源刷新意图；新不可变staged版本提交后，以platform_account旧credential_version/secret_ref CAS切新pointer并同UoW将版本committed/写回执及Outbox。pointer提交未知查原，不重发供应商refresh。
- 外部刷新已受理但本地密文未保存且无法查证，按原run/step unknown停新外发、必要时重新授权；不能盲重试一次性refresh token。对应状态不伪造为成功/已撤销。
- 只有固定Store adapter可解密，当前账号/租户/调用purpose先核；普通DTO只ref/key_id/状态/到期，无ciphertext/nonce/Token。后台配置/审计也不返回密文制品。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="distribution_dead_letter"></a>

## distribution_dead_letter — 本域死信（distribution 实例）

**表含义**：投递/任务失败后的安全重放证据与审批命令。

**逻辑定义**：DBT-068；**所属模块**：distribution；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1241）；**字段数**：27。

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
| `idx_distribution_dead_letter_03c2356` | IX | `tenant_id, library_id, created_at, dead_id` |
| `uk_distribution_dead_letter_412e759` | UK | `scope_key, source_service, consumer_name, source_message_id` |
| `idx_distribution_dead_letter_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="distribution_idempotency_record"></a>

## distribution_idempotency_record — 命令幂等记录（distribution 实例）

**表含义**：请求hash与结果/unknown，防API重试重复副作用。

**逻辑定义**：DBT-069；**所属模块**：distribution；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1276）；**字段数**：18。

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
| `uk_distribution_idempotency_record_a7ba3e7` | UK | `scope_key, caller_service, operation, key_hash` |
| `idx_distribution_idempotency_record_d9a78ec` | IX | `status, lease_until` |
| `idx_distribution_idempotency_record_2d21d1c` | IX | `expires_at` |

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


<a id="distribution_inbox_receipt"></a>

## distribution_inbox_receipt — 消费去重回执（distribution 实例）

**表含义**：本域消费事件与业务改动同事务去重。

**逻辑定义**：DBT-070；**所属模块**：distribution；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1302）；**字段数**：14。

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
| `uk_distribution_inbox_receipt_7899add` | UK | `scope_key, source_service, consumer_name, event_id` |
| `idx_distribution_inbox_receipt_04554ae` | IX | `status, created_at` |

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


<a id="distribution_outbox_event"></a>

## distribution_outbox_event — 可靠发件箱（distribution 实例）

**表含义**：业务同事务记录工作派发或跨模块事件，分别交Celery Redis Broker（内层签名V3）或本地目标Inbox处理器。

**逻辑定义**：DBT-071；**所属模块**：distribution；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行1323）；**字段数**：24。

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
| `idx_distribution_outbox_event_6105863` | IX | `tenant_id, library_id, created_at, event_id` |
| `uk_distribution_outbox_event_b76c6d7` | UK | `scope_key, aggregate_type, aggregate_id, aggregate_revision, event_type` |
| `idx_distribution_outbox_event_566d541` | IX | `status, available_at, event_id` |
| `idx_distribution_outbox_event_d9a78ec` | IX | `status, lease_until` |
| `idx_distribution_outbox_event_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="distribution_platform_account"></a>

## distribution_platform_account — 外部平台账号

**表含义**：外部账号身份、授权范围与Secret引用，不是登录账号。

**逻辑定义**：DBT-043；**所属模块**：distribution；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行109）；**字段数**：23。

**生命周期**：轮换/撤销后阻断新外发；不明文存token。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`pa_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `pa_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 外部平台账号主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `platform` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 外部内容平台编码；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：douyin, xiaohongshu, weixin, kuaishou, bilibili | UK组成列 |
| `external_account_id` | VARCHAR(191) | 否 | 未声明DB默认 | 外部平台账号标识；外部平台账号的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `auth_status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'unauthorized' | 授权状态；具体允许值见本行枚举规则 | 赋值：'unauthorized'；规则：允许值：authorized, unauthorized, expired, expiring_soon | — |
| `auth_expire` | DATETIME(6) | 是 | NULL | 授权到期时间；外部平台账号的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `sync_frequency` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'daily' | 同步频率；具体允许值见本行枚举规则 | 赋值：'daily'；规则：允许值：daily, every_6h, hourly, manual | — |
| `sync_status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'normal' | 同步状态；具体允许值见本行枚举规则 | 赋值：'normal'；规则：允许值：normal, syncing, failed, expired | — |
| `sync_time_of_day` | TIME | 否 | '08:00' | 账号原时区的每日同步时刻，结合timezone计算UTC；不是带日期的UTC时间戳 | 赋值：'08:00'；规则：本表规则及关联约束 | — |
| `rpa_enabled` | TINYINT(1) | 否 | 0 | 是否启用受控RPA；外部平台账号的业务字段 | 赋值：0；规则：只能0或1 | — |
| `timezone` | VARCHAR(512) | 否 | 'Asia/Shanghai' | 平台账号原始时区；外部平台账号的业务字段 | 赋值：'Asia/Shanghai'；规则：本表规则及关联约束 | — |
| `api_available` | TINYINT(1) | 否 | 1 | 是否具备平台API能力；外部平台账号的业务字段 | 赋值：1；规则：只能0或1 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `secret_ref` | VARCHAR(255) | 是 | NULL | 凭据管理系统引用；外部平台账号的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `key_id` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 加密或签名密钥版本；外部平台账号的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `scopes` | JSON | 否 | 未声明DB默认 | 平台授权范围；外部平台账号的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `credential_version` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 凭据修订号；外部平台账号的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `revoked_at` | DATETIME(6) | 是 | NULL | 撤销时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `pa_id` |
| `uk_platform_account_d4bb735` | UK | `tenant_id, pa_id` |
| `idx_platform_account_43f1e42` | IX | `tenant_id, library_id, created_at, pa_id` |
| `uk_platform_account_755e754` | UK | `tenant_id, library_id, pa_id` |
| `uk_platform_account_c746eb6` | UK | `tenant_id, library_id, platform, external_account_id` |
| `idx_platform_account_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[distribution_credential_version](distribution.md#distribution_credential_version)（REL-431，`fk_distribution_credential_version_rel431`）；[distribution_publish_task](distribution.md#distribution_publish_task)（REL-229，`fk_distribution_publish_task_rel229`）；[distribution_publish_receipt](distribution.md#distribution_publish_receipt)（REL-233，`fk_distribution_publish_receipt_rel233`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-074 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-075 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-076 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-343 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- external_account_id是平台用户标识；本地资源pa_id才参与发布授权关联。静态client Secret只读挂载；动态Token只在distribution_credential_version密文存储，secret_ref指其不可变版本；旧token_cipher若实际存在需受审迁移后移除。
- 同步TIME按timezone解释再计算UTC；凭据撤销/轮换不直接覆盖已发布回执，平台scope过期阻断新外发。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="distribution_publish_receipt"></a>

## distribution_publish_receipt — 平台回执

**表含义**：验签/去重后的外部事件与发布结果证据。

**逻辑定义**：DBT-044；**所属模块**：distribution；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行219）；**字段数**：20。

**生命周期**：旧回执不回退终态，保留对账状态。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`receipt_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `receipt_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 平台回执主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列 |
| `publish_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 已关联发布任务；可信但无法匹配时NULL并留orphaned，tenant从平台账号得出 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `platform` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 外部内容平台编码；平台回执的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `provider_account_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 分发域platform_account.pa_id；不是sparkrise.ai_provider_account。由验证后的平台连接配置映射 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `provider_event_id` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 供应商事件标识；平台回执的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `external_publish_id` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 平台外部发布标识；平台回执的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `receipt_state` | VARCHAR(24) | 否 | 未声明DB默认 | 已验证回执状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：accepted, publishing, succeeded, failed, unknown, cancelled, orphaned | — |
| `signature_verified` | TINYINT(1) | 否 | 未声明DB默认 | 是否通过验签；平台回执的业务字段 | 赋值：无；由应用显式写入；规则：只能0或1 | — |
| `payload_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范载荷SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `evidence_ref` | VARCHAR(1024) | 是 | NULL | 不可变审核/回执证据的受控对象引用，不是永久下载URL | 赋值：NULL；规则：本表规则及关联约束 | — |
| `provider_occurred_at` | DATETIME(6) | 是 | NULL | 供应商事件发生时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `verification_method` | VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可信来源验证方式：signature或authenticated_poll；不能将未验签回调伪装为轮询 | 赋值：无；应用显式写入；规则：允许值：signature, authenticated_poll | — |
| `verified` | TINYINT(1) | 否 | 未声明DB默认 | 可信来源已验证标志，0/1；signature方式要求signature_verified=1，轮询必须来自已认证平台适配器 | 赋值：无；应用显式写入；规则：只能0或1 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `receipt_id` |
| `uk_publish_receipt_fee1950` | UK | `tenant_id, receipt_id` |
| `idx_publish_receipt_4cfccd2` | IX | `tenant_id, library_id, created_at, receipt_id` |
| `uk_publish_receipt_4d12dfc` | UK | `platform, provider_account_ref, provider_event_id` |
| `idx_publish_receipt_3dc543a` | IX | `tenant_id, publish_id, created_at` |
| `idx_publish_receipt_a1fb000` | IX | `tenant_id, publish_id` |
| `idx_publish_receipt_34c0c6f` | IX | `tenant_id, provider_account_ref` |
| `idx_publish_receipt_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_distribution_publish_receipt_rel232` / REL-232 | `tenant_id, publish_id` → [distribution_publish_task](distribution.md#distribution_publish_task).`tenant_id, publish_id` | [ddl-DB-04.sql](../ddl-DB-04.sql)：建表内 |
| `fk_distribution_publish_receipt_rel233` / REL-233 | `tenant_id, provider_account_ref` → [distribution_platform_account](distribution.md#distribution_platform_account).`tenant_id, pa_id` | [ddl-DB-04.sql](../ddl-DB-04.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-156 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-157 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-158 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-366 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- 待关联回执的tenant/workspace/library从已验证platform_account取得；publish_id为空时只留orphaned，不自动重新发布。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="distribution_publish_task"></a>

## distribution_publish_task — 单平台发布任务

**表含义**：确认作品/文案、排期和独立发布run。

**逻辑定义**：DBT-045；**所属模块**：distribution；**初始化批次**：[ddl-DB-04.sql](../ddl-DB-04.sql)（建表说明起始行171）；**字段数**：36。

**生命周期**：未知先查单，不盲重发；批次部分成功逐项留存。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`publish_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `publish_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 单平台发布任务主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `content_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 规划域日历内容条目标识，不是成片ID；跨服务时为逻辑引用 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `batch_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 平台发布批次标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `platform` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 外部内容平台编码；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：douyin, xiaohongshu, weixin, kuaishou, bilibili | — |
| `external_account_id` | VARCHAR(191) | 否 | 未声明DB默认 | 外部平台账号标识；单平台发布任务的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `title` | VARCHAR(255) | 是 | '' | 标题；单平台发布任务的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `tags` | JSON | 否 | 未声明DB默认 | 手工标签；单平台发布任务的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `description` | LONGTEXT | 是 | 未声明DB默认 | 说明；单平台发布任务的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `cover_key` | VARCHAR(1024) | 是 | '' | 封面稳定对象键投影；单平台发布任务的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `ratio` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 是 | '' | 画面宽高比；具体允许值见本行枚举规则 | 赋值：''；规则：允许值：, 9:16, 3:4, 16:9, 1:1 | — |
| `schedule_time` | DATETIME(6) | 是 | NULL | 标准化UTC发布时间；单平台发布任务的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `schedule_tz` | VARCHAR(512) | 否 | 'Asia/Shanghai' | 用户原始排期时区；单平台发布任务的业务字段 | 赋值：'Asia/Shanghai'；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'queued' | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：'queued'；规则：允许值：queued, publishing, success, failed | — |
| `error_code` | VARCHAR(512) | 是 | '' | 标准错误码；单平台发布任务的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `rpa_risk` | BIGINT | 否 | 0 | RPA风险标记；单平台发布任务的业务字段 | 赋值：0；规则：本表规则及关联约束 | — |
| `published_url` | VARCHAR(1024) | 是 | '' | 平台公开作品地址；单平台发布任务的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `platform_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 平台授权账号资源标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `workflow_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `last_run_version` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 已同步的运行状态版本；单平台发布任务的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `artifact_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 最终产物标识；参见本表关系/跨域引用约束 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `artifact_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 被冻结的资产产物版本，发布不得自动改用较新版本 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `script_revision_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 规划域不可变脚本修订标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `source_snapshot` | JSON | 否 | 未声明DB默认 | 固定的输入来源快照；单平台发布任务的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `publish_command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 发布命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `external_publish_id` | VARCHAR(191) | 是 | NULL | 平台外部发布标识；单平台发布任务的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `outcome_state` | VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 外部副作用对账状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：not_submitted, accepted, published, failed, unknown, cancelled | — |
| `approved_by` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 批准该高风险操作的登录账号ID，须核验权限与输入版本 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `approval_input_hash` | BINARY(32) | 是 | NULL | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列 |
| `scope_snapshot` | JSON | 否 | 未声明DB默认 | JS-17：接受时固定node/祖先ID路径、语义profile版本/hash、schema版本、tree/authz版本和来源；不被当前树改写 | 赋值：无；由应用显式写入；规则：有库上下文必须完整；仅该列允许NULL且无库合法调用时可NULL；执行副作用仍复核当前权限/许可，快照不授予权限 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `publish_id` |
| `uk_publish_task_a1fb000` | UK | `tenant_id, publish_id` |
| `idx_publish_task_7549510` | IX | `tenant_id, library_id, created_at, publish_id` |
| `idx_publish_task_943e5c0` | IX | `tenant_id, library_id, platform_account_id` |
| `idx_publish_task_9acb10f` | IX | `tenant_id, workflow_run_id` |
| `uk_publish_task_d8907bd` | UK | `tenant_id, publish_command_id` |
| `idx_publish_task_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_distribution_publish_task_rel229` / REL-229 | `tenant_id, library_id, platform_account_id` → [distribution_platform_account](distribution.md#distribution_platform_account).`tenant_id, library_id, pa_id` | [ddl-DB-04.sql](../ddl-DB-04.sql)：建表内 |
| `fk_distribution_publish_task_rel290` / REL-290 | `tenant_id, workflow_run_id` → [distribution_workflow_run](distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[distribution_publish_receipt](distribution.md#distribution_publish_receipt)（REL-232，`fk_distribution_publish_receipt_rel232`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-077 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-078 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-079 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-230 | `artifact_id` → [asset_artifact](asset.md#asset_artifact).`artifact_id` | N:1 |
| REL-231 | `script_revision_ref` → [plan_script_revision](plan.md#plan_script_revision).`script_revision_id` | N:1 |
| REL-344 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- 每平台/账号独立命令与run；确认作品/文案/排期hash后才外发。批次仅聚合，不整批重发成功项。
- outcome_state=unknown时先查单/人工处理；status为受控查询投影，不能用timeout推断未发布。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="distribution_workflow_approval"></a>

## distribution_workflow_approval — 人工审批（distribution 实例）

**表含义**：输入hash/修订绑定的高风险动作批准。

**逻辑定义**：DBT-072；**所属模块**：distribution；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行1057）；**字段数**：18。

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
| `uk_distribution_workflow_approval_812c2a9` | UK | `tenant_id, approval_id` |
| `idx_distribution_workflow_approval_fa5b92f` | IX | `tenant_id, library_id, created_at, approval_id` |
| `uk_distribution_workflow_approval_3f52381` | UK | `tenant_id, run_id, action_key, input_hash` |
| `idx_distribution_workflow_approval_16ca453` | IX | `tenant_id, status, expires_at` |
| `idx_distribution_workflow_approval_f1bad79` | IX | `tenant_id, run_id` |
| `idx_distribution_workflow_approval_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_distribution_workflow_approval_rel298` / REL-298 | `tenant_id, run_id` → [distribution_workflow_run](distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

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


<a id="distribution_workflow_attempt"></a>

## distribution_workflow_attempt — 执行尝试（distribution 实例）

**表含义**：每次Worker领取/心跳/终结与epoch证据。

**逻辑定义**：DBT-073；**所属模块**：distribution；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行1087）；**字段数**：20。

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
| `uk_distribution_workflow_attempt_7195c3c` | UK | `tenant_id, attempt_id` |
| `idx_distribution_workflow_attempt_b4c0e0f` | IX | `tenant_id, library_id, created_at, attempt_id` |
| `uk_distribution_workflow_attempt_e1a4f60` | UK | `tenant_id, run_id, attempt_no` |
| `uk_distribution_workflow_attempt_84157cb` | UK | `tenant_id, run_id, lease_epoch` |
| `idx_distribution_workflow_attempt_f16af33` | IX | `status, heartbeat_at` |
| `idx_distribution_workflow_attempt_f1bad79` | IX | `tenant_id, run_id` |
| `idx_distribution_workflow_attempt_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_distribution_workflow_attempt_rel296` / REL-296 | `tenant_id, run_id` → [distribution_workflow_run](distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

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


<a id="distribution_workflow_event"></a>

## distribution_workflow_event — 运行事件（distribution 实例）

**表含义**：单run递增序列的不可变事件，用于SSE恢复。

**逻辑定义**：DBT-074；**所属模块**：distribution；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行1120）；**字段数**：17。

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
| `uk_distribution_workflow_event_e60d2ad` | UK | `tenant_id, event_id` |
| `idx_distribution_workflow_event_6105863` | IX | `tenant_id, library_id, created_at, event_id` |
| `uk_distribution_workflow_event_65b006d` | UK | `tenant_id, run_id, seq` |
| `idx_distribution_workflow_event_65b006d` | IX | `tenant_id, run_id, seq` |
| `idx_distribution_workflow_event_7f8671b` | IX | `created_at, event_id` |
| `idx_distribution_workflow_event_f1bad79` | IX | `tenant_id, run_id` |
| `idx_distribution_workflow_event_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_distribution_workflow_event_rel297` / REL-297 | `tenant_id, run_id` → [distribution_workflow_run](distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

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


<a id="distribution_workflow_run"></a>

## distribution_workflow_run — 业务工作流运行（distribution 实例）

**表含义**：本域任务的状态/租约/输入版本与SSE重放根。

**逻辑定义**：DBT-075；**所属模块**：distribution；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行973）；**字段数**：40。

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
| `uk_distribution_workflow_run_f1bad79` | UK | `tenant_id, run_id` |
| `idx_distribution_workflow_run_5ebea39` | IX | `tenant_id, library_id, created_at, run_id` |
| `uk_distribution_workflow_run_edcad8c` | UK | `tenant_id, command_id` |
| `idx_distribution_workflow_run_a174557` | IX | `status, next_attempt_at, priority, run_id` |
| `idx_distribution_workflow_run_d9a78ec` | IX | `status, lease_until` |
| `idx_distribution_workflow_run_922354d` | IX | `tenant_id, library_id, business_node_id` |
| `idx_distribution_workflow_run_8bf142b` | IX | `tenant_id, private_account_id, conversation_id` |
| `uk_distribution_workflow_run_a64ba88` | UK | `tenant_id, private_account_id, conversation_id, run_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[distribution_audit_record](distribution.md#distribution_audit_record)（REL-299，`fk_distribution_audit_record_rel299`）；[distribution_workflow_approval](distribution.md#distribution_workflow_approval)（REL-298，`fk_distribution_workflow_approval_rel298`）；[distribution_workflow_attempt](distribution.md#distribution_workflow_attempt)（REL-296，`fk_distribution_workflow_attempt_rel296`）；[distribution_workflow_event](distribution.md#distribution_workflow_event)（REL-297，`fk_distribution_workflow_event_rel297`）；[distribution_workflow_step](distribution.md#distribution_workflow_step)（REL-295，`fk_distribution_workflow_step_rel295`）；[distribution_publish_task](distribution.md#distribution_publish_task)（REL-290，`fk_distribution_publish_task_rel290`）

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


<a id="distribution_workflow_step"></a>

## distribution_workflow_step — 已提交阶段（distribution 实例）

**表含义**：步骤精确调用输入快照/hash/版本、结果和供应商调用引用。

**逻辑定义**：DBT-076；**所属模块**：distribution；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行1150）；**字段数**：19。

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
| `uk_distribution_workflow_step_998f380` | UK | `tenant_id, step_id` |
| `idx_distribution_workflow_step_c594c77` | IX | `tenant_id, library_id, created_at, step_id` |
| `uk_distribution_workflow_step_69abdda` | UK | `tenant_id, run_id, step_key, step_version, input_hash` |
| `idx_distribution_workflow_step_7edf43c` | IX | `run_id, status` |
| `idx_distribution_workflow_step_f1bad79` | IX | `tenant_id, run_id` |
| `idx_distribution_workflow_step_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_distribution_workflow_step_rel295` / REL-295 | `tenant_id, run_id` → [distribution_workflow_run](distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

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
