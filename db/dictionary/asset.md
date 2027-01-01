# asset模块数据库字典

日期：2027-01-01。用途：素材库、层级、素材版本、检索与产物。本模块43张激活表，814列。返回[数据库入口](../README.md)；[完整关系说明](../RELATIONSHIPS.md)。

本文件是冻结DDL的阅读投影；类型/NULL/默认/键来自SQL，业务规则来自字段设计源，应用规则不冒充数据库CHECK。无真实数据库连接或生产验收。字段中的JS编号与通用规则见[字段约定](../FIELD-CONVENTIONS.md)。

## 表目录

- [asset_ai_label_record：AI生成标识证据](#asset_ai_label_record)
- [asset_alert_record：本域告警状态（asset 实例）](#asset_alert_record)
- [asset_artifact：最终产物](#asset_artifact)
- [asset_asset：素材主档](#asset_asset)
- [asset_asset_license：素材版本许可](#asset_asset_license)
- [asset_asset_reference：跨域资源引用登记](#asset_asset_reference)
- [asset_asset_version：素材不可变版本](#asset_asset_version)
- [asset_audit_record：领域审核记录（asset 实例）](#asset_audit_record)
- [asset_avatar：数字人形象](#asset_avatar)
- [asset_brand_profile：品牌档案](#asset_brand_profile)
- [asset_business_hierarchy：素材库业务层级状态](#asset_business_hierarchy)
- [asset_business_node：公司品牌产品及通用业务节点](#asset_business_node)
- [asset_business_node_closure：业务节点祖先查询投影](#asset_business_node_closure)
- [asset_category：素材分类与标签树](#asset_category)
- [asset_chunk：检索分块元数据](#asset_chunk)
- [asset_company_profile：公司节点业务资料](#asset_company_profile)
- [asset_configuration_binding：受控配置生效绑定及版本守卫（asset 实例）](#asset_configuration_binding)
- [asset_configuration_version：受控配置文档版本（asset 实例）](#asset_configuration_version)
- [asset_custom_field_def：自定义字段定义](#asset_custom_field_def)
- [asset_custom_field_value：自定义字段值](#asset_custom_field_value)
- [asset_dead_letter：本域死信（asset 实例）](#asset_dead_letter)
- [asset_export_file：导出文件](#asset_export_file)
- [asset_export_record：导出操作记录](#asset_export_record)
- [asset_hierarchy_change：层级变更不可变审计](#asset_hierarchy_change)
- [asset_hierarchy_schema：不可变业务层级配置](#asset_hierarchy_schema)
- [asset_idempotency_record：命令幂等记录（asset 实例）](#asset_idempotency_record)
- [asset_inbox_receipt：消费去重回执（asset 实例）](#asset_inbox_receipt)
- [asset_index_sync_task：索引同步任务](#asset_index_sync_task)
- [asset_index_version：文本或视觉索引版本](#asset_index_version)
- [asset_knowledge：知识资料](#asset_knowledge)
- [asset_library：素材库与界面项目](#asset_library)
- [asset_migration_record：资产复制迁移记录](#asset_migration_record)
- [asset_model_access_policy：模型选用权限](#asset_model_access_policy)
- [asset_object_manifest：对象存储清单](#asset_object_manifest)
- [asset_outbox_event：可靠发件箱（asset 实例）](#asset_outbox_event)
- [asset_parse_task：素材解析业务任务](#asset_parse_task)
- [asset_product_profile：产品节点业务资料](#asset_product_profile)
- [asset_stage_cache：摄入阶段缓存](#asset_stage_cache)
- [asset_workflow_approval：人工审批（asset 实例）](#asset_workflow_approval)
- [asset_workflow_attempt：执行尝试（asset 实例）](#asset_workflow_attempt)
- [asset_workflow_event：运行事件（asset 实例）](#asset_workflow_event)
- [asset_workflow_run：业务工作流运行（asset 实例）](#asset_workflow_run)
- [asset_workflow_step：已提交阶段（asset 实例）](#asset_workflow_step)

<a id="asset_ai_label_record"></a>

## asset_ai_label_record — AI生成标识证据

**表含义**：产物/导出版本的标识规范、注入证据与hash。

**逻辑定义**：DBT-014；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行358）；**字段数**：16。

**生命周期**：不因删除对象抹除必要来源证明。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`label_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `label_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | AI生成标识证据主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `target_type` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目标对象类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：artifact, export, edit_version | UK组成列 |
| `target_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 带target_type的目标业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `label_text` | VARCHAR(512) | 否 | 未声明DB默认 | AI标识展示文字；AI生成标识证据的业务字段 | 赋值：'AI生成'；规则：本表规则及关联约束 | — |
| `injected_at` | DATETIME(6) | 否 | 未声明DB默认 | AI标识注入时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `target_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 目标业务版本；AI生成标识证据的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `specification_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | AI标识规范版本；AI生成标识证据的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `evidence_object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 证据对象清单标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `evidence_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `label_id` |
| `uk_ai_label_record_c776d7d` | UK | `tenant_id, label_id` |
| `idx_ai_label_record_1b57013` | IX | `tenant_id, library_id, created_at, label_id` |
| `idx_ai_label_record_2693a13` | IX | `tenant_id, library_id` |
| `idx_ai_label_record_511f23f` | IX | `tenant_id, evidence_object_id` |
| `uk_ai_label_record_41c957a` | UK | `tenant_id, target_type, target_id, target_revision, specification_version` |
| `idx_ai_label_record_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_ai_label_record_rel073` / REL-073 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_ai_label_record_rel204` / REL-204 | `tenant_id, evidence_object_id` → [asset_object_manifest](asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_ai_label_record_rel342` / REL-342 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-071 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-072 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- target_type与target_revision固定，label_hash/证据不能只记泛ID；实际标识注入/可见性仍需媒体验收。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_alert_record"></a>

## asset_alert_record — 本域告警状态（asset 实例）

**表含义**：告警去重、送达/恢复与次数，非业务成功真值。

**逻辑定义**：DBT-066；**所属模块**：asset；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行748）；**字段数**：24。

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
| `idx_asset_alert_record_8b7ca94` | IX | `tenant_id, library_id, created_at, alert_id` |
| `uk_asset_alert_record_396d228` | UK | `scope_key, dedup_key` |
| `idx_asset_alert_record_eb06752` | IX | `status, delivery_status, last_seen_at` |
| `idx_asset_alert_record_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="asset_artifact"></a>

## asset_artifact — 最终产物

**表含义**：由有效执行租约提交的成片/封面与来源版本元数据。

**逻辑定义**：DBT-015；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行385）；**字段数**：29。

**生命周期**：版本不可变、归档/软删，历史计费追溯保留。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`artifact_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `artifact_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 最终产物主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `content_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 规划域日历内容条目标识，不是成片ID；跨服务时为逻辑引用 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `task_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 生产域generate_task业务标识，不是队列ID或workflow_run_id | 赋值：NULL；规则：本表规则及关联约束 | — |
| `version_no` | BIGINT UNSIGNED | 否 | 1 | 业务版本序号；最终产物的业务字段 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'generated' | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：'generated'；规则：允许值：draft, confirmed, generating, generated, generate_failed, editing, ready, publishing, publish_failed, published, archived | — |
| `archived` | TINYINT(1) | 否 | 0 | 是否已归档；最终产物的业务字段 | 赋值：0；规则：只能0或1 | — |
| `file_key` | VARCHAR(1024) | 否 | '' | 稳定对象键投影；最终产物的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `cover_key` | VARCHAR(1024) | 是 | '' | 封面稳定对象键投影；最终产物的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `ai_label` | TINYINT(1) | 否 | 1 | 是否包含AI生成标识；最终产物的业务字段；查询展示快照/投影，不替代版本许可、登记来源和真实审核 | 赋值：1；规则：只能0或1 | — |
| `asset_refs` | JSON | 否 | 未声明DB默认 | 素材ID兼容列表；最终产物的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL；查询展示快照/投影，不替代版本许可、登记来源和真实审核 | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `producer_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 提交产物的业务服务；最终产物的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `producer_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 提交产物的业务运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `producer_attempt_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 产物提交方的workflow_attempt；按producer_service和producer_run_id查有效epoch，非asset库自己的执行尝试 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `producer_lease_epoch` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 提交产物时的执行租约版本；最终产物的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `registration_command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 产物登记命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 对象存储清单标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `cover_object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 封面对象清单标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `model_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `source_snapshot` | JSON | 否 | 未声明DB默认 | 固定的输入来源快照；最终产物的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `edit_version_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 生产域剪辑版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `deleted_at` | DATETIME(6) | 是 | NULL | 软删除时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |
| `scope_snapshot` | JSON | 否 | 未声明DB默认 | JS-17：接受时固定node/祖先ID路径、语义profile版本/hash、schema版本、tree/authz版本和来源；不被当前树改写 | 赋值：无；由应用显式写入；规则：有库上下文必须完整；仅该列允许NULL且无库合法调用时可NULL；执行副作用仍复核当前权限/许可，快照不授予权限 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `artifact_id` |
| `uk_artifact_e9c5dce` | UK | `tenant_id, artifact_id` |
| `idx_artifact_3e87c14` | IX | `tenant_id, library_id, created_at, artifact_id` |
| `idx_artifact_2693a13` | IX | `tenant_id, library_id` |
| `idx_artifact_a084be3` | IX | `tenant_id, object_id` |
| `idx_artifact_cc0f6c0` | IX | `tenant_id, cover_object_id` |
| `uk_artifact_95aa159` | UK | `tenant_id, producer_service, registration_command_id` |
| `idx_artifact_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_artifact_rel040` / REL-040 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_artifact_rel201` / REL-201 | `tenant_id, object_id` → [asset_object_manifest](asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_artifact_rel202` / REL-202 | `tenant_id, cover_object_id` → [asset_object_manifest](asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_artifact_rel331` / REL-331 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_export_record](asset.md#asset_export_record)（REL-212，`fk_asset_export_record_rel212`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-038 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-039 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-206 | `content_id` → [plan_content_item](plan.md#plan_content_item).`content_id` | N:1 |
| REL-207 | `task_id` → [production_generate_task](production.md#production_generate_task).`task_id` | N:1 |
| REL-208 | `edit_version_ref` → [production_edit_version](production.md#production_edit_version).`edit_id` | N:1 |
| REL-264 | `model_version_id` → [ai_model_version](ai.md#ai_model_version).`model_version_id` | N:1 |

### 应用规则与保留边界

- (producer_service,registration_command_id)在租户内幂等，验证run/attempt/epoch及私有临时对象后登记，旧Worker结果不能覆盖。
- task_id/content_id等跨域逻辑引用不建跨库外键；source_snapshot含每项不可变版本/hash/来源。
- 不能在资产登记后立即假报生成成功；生产finalizing需继续确认客户结算并完成本域run。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_asset"></a>

## asset_asset — 素材主档

**表含义**：素材当前版本入口与列表投影，不覆盖历史版本。

**逻辑定义**：DBT-016；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行614）；**字段数**：30。

**生命周期**：回收站软删，活跃引用释放后才物理清理。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`asset_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `asset_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材主档主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列；FK组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `category_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 分类标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `asset_type` | VARCHAR(512) | 否 | 未声明DB默认 | 素材类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：image, video, audio, logo, 3d | — |
| `file_key` | VARCHAR(1024) | 否 | 未声明DB默认 | 稳定对象键投影；素材主档的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `sha256` | BINARY(32) | 否 | 未声明DB默认 | 原始内容SHA256指纹；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `size_bytes` | BIGINT | 否 | 0 | 对象大小；素材主档的业务字段；单位byte，必须非负 | 赋值：0；规则：非负；业务序号/版本从1开始 | — |
| `duration_sec` | DOUBLE | 否 | 0 | 媒体时长；素材主档的业务字段；单位秒，起止边界/非负约束必须验证 | 赋值：0；规则：非负；业务序号/版本从1开始 | — |
| `tags` | JSON | 否 | 未声明DB默认 | 手工标签；素材主档的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `ai_tags` | JSON | 否 | 未声明DB默认 | 模型标签；素材主档的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'pending' | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：'pending'；规则：允许值：pending, parsing, success, failed | — |
| `version` | BIGINT | 否 | 1 | 当前版本号投影；素材主档的业务字段 | 赋值：1；规则：本表规则及关联约束 | — |
| `uploader` | VARCHAR(512) | 否 | 未声明DB默认 | 上传人标识；素材主档的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `license` | LONGTEXT | 是 | 未声明DB默认 | 查询接口版权声明文案投影，保留原文；权威可用性由asset_license及版本许可快照判定 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `auth_expire` | DATETIME(6) | 是 | NULL | 授权到期时间；素材主档的业务字段；查询展示快照/投影，不替代版本许可、登记来源和真实审核 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `channels` | JSON | 否 | 未声明DB默认 | 授权渠道列表；素材主档的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL；查询展示快照/投影，不替代版本许可、登记来源和真实审核 | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `commercial` | TINYINT(1) | 否 | 1 | 是否允许商业使用；素材主档的业务字段；查询展示快照/投影，不替代版本许可、登记来源和真实审核 | 赋值：1；规则：只能0或1 | — |
| `angles_3d` | JSON | 否 | 未声明DB默认 | 多角度预览元数据；素材主档的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `project_tags` | JSON | 否 | 未声明DB默认 | 项目标签分类ID列表；素材主档的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `degraded` | TINYINT(1) | 否 | 0 | 是否降级处理；素材主档的业务字段 | 赋值：0；规则：只能0或1 | — |
| `error_code` | VARCHAR(512) | 是 | '' | 标准错误码；素材主档的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `deleted_at` | DATETIME(6) | 是 | NULL | 软删除时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `current_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 当前有效版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `rights_status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 权利校验状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, valid, revoked, expired | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | UK组成列；IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `asset_id` |
| `uk_asset_f4b2751` | UK | `tenant_id, asset_id` |
| `idx_asset_ae19829` | IX | `tenant_id, library_id, created_at, asset_id` |
| `idx_asset_2693a13` | IX | `tenant_id, library_id` |
| `idx_asset_b98f05d` | IX | `tenant_id, library_id, category_id` |
| `uk_asset_07b259e` | UK | `tenant_id, library_id, asset_id` |
| `idx_asset_23e5eb6` | IX | `tenant_id, asset_id, current_version_id` |
| `uk_asset_03613d0` | UK | `tenant_id, library_id, business_node_id, sha256` |
| `idx_asset_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_asset_rel019` / REL-019 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_asset_rel188` / REL-188 | `tenant_id, library_id, category_id` → [asset_category](asset.md#asset_category).`tenant_id, library_id, category_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_asset_rel324` / REL-324 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_asset_rel191` / REL-191 | `tenant_id, asset_id, current_version_id` → [asset_asset_version](asset.md#asset_asset_version).`tenant_id, asset_id, version_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：批内延迟ALTER |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_asset_version](asset.md#asset_asset_version)（REL-190，`fk_asset_asset_version_rel190`）；[asset_parse_task](asset.md#asset_parse_task)（REL-193，`fk_asset_parse_task_rel193`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-017 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-018 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- file_url不持久化；版本来源来自asset_version/current_version_id，对象下载每次授权后短签名。
- sha256为32字节原内容hash，旧64位hex需验证再转换；同tenant/library/business_node内完整SHA去重；不同节点允许相同字节的独立资产/对象/许可，不返回其他节点ID。内容别名ast_+sha256前32hex仅用于原接口，不能作全局权限或业务主键。
- tags是手工标签，project_tags是category_id列表，ai_tags是模型结果；这些不是同一列的别名。
- 先软删→阻断新引用→校验活跃引用和许可→排空/释放→索引/对象水位满足后GC；历史版本不清空。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- 单素材只有一个归属节点；库公共归root、公司公共归company节点、产品专属归product节点。跨支引用必须另有明确授权和许可，不自动继承祖先公共素材。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_asset_license"></a>

## asset_asset_license — 素材版本许可

**表含义**：版权人、证据、商业使用渠道与许可期限。

**逻辑定义**：DBT-017；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行660）；**字段数**：15。

**生命周期**：撤权立即拦新用，异步索引传播。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`license_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `license_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材版本许可主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 工作空间标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `asset_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `license_version` | INT UNSIGNED | 否 | 未声明DB默认 | 许可版本；素材版本许可的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `commercial` | TINYINT(1) | 否 | 未声明DB默认 | 是否允许商业使用；素材版本许可的业务字段 | 赋值：无；由应用显式写入；规则：只能0或1 | — |
| `valid_from` | DATETIME(6) | 是 | NULL | 许可生效时间；素材版本许可的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `valid_until` | DATETIME(6) | 是 | NULL | 许可失效时间；素材版本许可的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `channels` | JSON | 否 | 未声明DB默认 | 授权渠道列表；素材版本许可的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `rights_holder` | VARCHAR(255) | 否 | 未声明DB默认 | 权利持有人；素材版本许可的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `evidence_object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 证据对象清单标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, valid, revoked, expired | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `license_id` |
| `uk_asset_license_34fa49b` | UK | `tenant_id, license_id` |
| `uk_asset_license_b24e563` | UK | `tenant_id, asset_version_id, license_version` |
| `idx_asset_license_043faf6` | IX | `tenant_id, status, valid_until` |
| `idx_asset_license_511f23f` | IX | `tenant_id, evidence_object_id` |
| `idx_asset_license_34dd1e7` | IX | `tenant_id, workspace_id, asset_version_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_asset_license_rel205` / REL-205 | `tenant_id, evidence_object_id` → [asset_object_manifest](asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_asset_license_rel214` / REL-214 | `tenant_id, workspace_id, asset_version_id` → [asset_asset_version](asset.md#asset_asset_version).`tenant_id, workspace_id, version_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：批内延迟ALTER |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-133 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-134 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- 只归一素材版本许可；avatar/knowledge权利元数据目前由各自实体及消费者快照维护，不能把它们ID塞进asset_version_id。
- valid_until为空表示本字段未限定到期，不等于无渠道/授权要求；revoked立即拦新用，索引副本不是权限真值。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_asset_reference"></a>

## asset_asset_reference — 跨域资源引用登记

**表含义**：消费域对素材版本/数字人/知识修订的登记与释放。

**逻辑定义**：DBT-018；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行426）；**字段数**：20。

**生命周期**：释放幂等并与消费者对账，非缓存计数。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`reference_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `reference_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 跨域资源引用登记主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `resource_type` | VARCHAR(32) | 否 | 未声明DB默认 | 引用资源类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：asset_version, avatar, knowledge, business_node, artifact | UK组成列；IX组成列 |
| `resource_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | asset_version类型填逻辑asset_id，resource_revision填version_no、source_version_id填version_id；avatar/knowledge分别填对应实体ID | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `resource_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 素材version_no或数字人/知识当前被消费修订；配合快照hash保历史，修改当前资源不覆盖消费版本 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `source_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 来源不可变版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `consumer_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 引用消费服务；跨域资源引用登记的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `consumer_type` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 消费业务类型；跨域资源引用登记的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `consumer_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 消费域业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `consumer_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 消费业务版本；跨域资源引用登记的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `purpose` | VARCHAR(32) | 否 | 未声明DB默认 | 资源使用目的；跨域资源引用登记的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：active, released | IX组成列 |
| `release_event_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 资源释放来源事件标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `resource_snapshot_hash` | BINARY(32) | 否 | 未声明DB默认 | 注册引用时权威资源版本/参数/许可快照的SHA256；与消费者固定输入对账，不能只比ID | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `reference_id` |
| `uk_asset_reference_af9e3d5` | UK | `tenant_id, reference_id` |
| `idx_asset_reference_7e87a95` | IX | `tenant_id, library_id, created_at, reference_id` |
| `uk_asset_reference_c0ec7e6` | UK | `tenant_id, resource_type, resource_id, resource_revision, consumer_service, consumer_id, consumer_revision, purpose` |
| `idx_asset_reference_8c0bb9e` | IX | `tenant_id, resource_type, resource_id, status` |
| `idx_asset_reference_2693a13` | IX | `tenant_id, library_id` |
| `idx_asset_reference_9035bc9` | IX | `tenant_id, source_version_id` |
| `idx_asset_reference_1ec193c` | IX | `tenant_id, consumer_service, consumer_id, status` |
| `idx_asset_reference_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_asset_reference_rel137` / REL-137 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_asset_reference_rel215` / REL-215 | `tenant_id, source_version_id` → [asset_asset_version](asset.md#asset_asset_version).`tenant_id, version_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_asset_reference_rel360` / REL-360 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-135 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-136 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- asset_version分支resource_id=asset_id、resource_revision=version_no、source_version_id=version_id；avatar/knowledge分支source_version_id必须NULL且快照hash可核对。
- 登记/释放按消费域对象+版本+purpose幂等；消费者完成/撤销后释放并定期对账，不能用Redis引用计数决定物理删除。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- business_node分支用于purpose=scope_pin：resource_id=node_id、source_version_id=NULL、resource_snapshot_hash为路径ID/type/profile_kind摘要；与移动同根锁。覆盖子树的祖先pin也算冲突，未知拥有域结果不得按TTL释放。
- artifact分支用于发布/导出保活：resource_id=artifact_id，resource_revision=artifact.version_no，source_version_id=NULL；hash绑定不可变媒体object_version/sha256/标识证据，不以archive导致的行revision变化偷换媒体。登记/GC同asset根锁，活跃/unknown消费者未确认终结不得按TTL释放。
- wire asset_version引用id=version_id、revision=version_no，由asset转换为本表resource_id=asset_id/source_version_id=version_id；禁止消费者把version_id直接写resource_id。artifact wire id=artifact_id/revision=version_no；If-Match仍为行revision，不混用。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_asset_version"></a>

## asset_asset_version — 素材不可变版本

**表含义**：对象、指纹、长度和使用许可快照。

**逻辑定义**：DBT-019；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行686）；**字段数**：19。

**生命周期**：仅新增版本，物理对象按引用/保留期GC。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`version_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材不可变版本主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `asset_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `version_no` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 业务版本序号；素材不可变版本的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `file_key` | VARCHAR(1024) | 否 | 未声明DB默认 | 稳定对象键投影；素材不可变版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `sha256` | BINARY(32) | 否 | 未声明DB默认 | 原始内容SHA256指纹；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `size_bytes` | BIGINT | 否 | 0 | 对象大小；素材不可变版本的业务字段；单位byte，必须非负 | 赋值：0；规则：非负；业务序号/版本从1开始 | — |
| `note` | VARCHAR(512) | 是 | '' | 版本说明；素材不可变版本的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `operator` | VARCHAR(512) | 否 | 未声明DB默认 | 操作账号标识；素材不可变版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 对象存储清单标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `mime` | VARCHAR(128) | 否 | 未声明DB默认 | 对象媒体类型；素材不可变版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `license_snapshot` | JSON | 否 | 未声明DB默认 | 使用时许可快照；素材不可变版本的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `source_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 来源业务修订号；素材不可变版本的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `version_id` |
| `uk_asset_version_0308b1d` | UK | `tenant_id, version_id` |
| `idx_asset_version_0766b87` | IX | `tenant_id, library_id, created_at, version_id` |
| `idx_asset_version_2693a13` | IX | `tenant_id, library_id` |
| `idx_asset_version_07b259e` | IX | `tenant_id, library_id, asset_id` |
| `uk_asset_version_9f5cd03` | UK | `tenant_id, asset_id, version_id` |
| `idx_asset_version_a084be3` | IX | `tenant_id, object_id` |
| `uk_asset_version_fce4be4` | UK | `tenant_id, workspace_id, version_id` |
| `uk_asset_version_a9b5cea` | UK | `tenant_id, asset_id, version_no` |
| `idx_asset_version_922354d` | IX | `tenant_id, library_id, business_node_id` |
| `idx_asset_version_uid_scope` | IX | `tenant_id, library_id, business_node_id, sha256, version_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_asset_version_rel022` / REL-022 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_asset_version_rel192` / REL-192 | `tenant_id, object_id` → [asset_object_manifest](asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_asset_version_rel325` / REL-325 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_asset_version_rel190` / REL-190 | `tenant_id, library_id, asset_id` → [asset_asset](asset.md#asset_asset).`tenant_id, library_id, asset_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：批内延迟ALTER |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_asset](asset.md#asset_asset)（REL-191，`fk_asset_asset_rel191`）；[asset_stage_cache](asset.md#asset_stage_cache)（REL-194，`fk_asset_stage_cache_rel194`）；[asset_chunk](asset.md#asset_chunk)（REL-195，`fk_asset_chunk_rel195`）；[asset_asset_license](asset.md#asset_asset_license)（REL-214，`fk_asset_asset_license_rel214`）；[asset_asset_reference](asset.md#asset_asset_reference)（REL-215，`fk_asset_asset_reference_rel215`）；[asset_parse_task](asset.md#asset_parse_task)（REL-301，`fk_asset_parse_task_rel301`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-020 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-021 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- asset_uid是该不可变版本sha256派生的外部内容别名，不新增存储列。GET /ai/assets/{asset_uid}须scope＋必要version_id；同前缀多版本不猜最新，相异完整SHA碰撞不误合并。重复上传只在同节点/完整SHA/许可用途一致时复用，许可变化显式新版本；节点间不自动物理去重。

- 每个asset/version_no唯一；对象/sha/大小/许可快照提交后不可覆盖。版本替换新增记录，不覆盖原对象键。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_audit_record"></a>

## asset_audit_record — 领域审核记录（asset 实例）

**表含义**：本域内容审核/规则决策和模型证据，非安全审计总表。

**逻辑定义**：DBT-067；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行512）；**字段数**：21。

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
| `uk_asset_audit_record_7ec3118` | UK | `tenant_id, audit_id` |
| `idx_asset_audit_record_464b435` | IX | `tenant_id, library_id, created_at, audit_id` |
| `idx_asset_audit_record_ce93a67` | IX | `tenant_id, workflow_run_ref` |
| `idx_asset_audit_record_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_audit_record_rel299` / REL-299 | `tenant_id, workflow_run_ref` → [asset_workflow_run](asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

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


<a id="asset_avatar"></a>

## asset_avatar — 数字人形象

**表含义**：参数化形象配置与授权证据；不冒充真实驱动引擎。

**逻辑定义**：DBT-020；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行467）；**字段数**：19。

**生命周期**：退役保护活跃任务，历史参数快照留存。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`avatar_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `avatar_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 数字人形象主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `avatar_name` | VARCHAR(255) | 否 | 未声明DB默认 | 数字人形象名称；数字人形象的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `params` | JSON | 否 | 未声明DB默认 | 数字人参数快照；数字人形象的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `auth_expire` | DATETIME(6) | 否 | 未声明DB默认 | 授权到期时间；数字人形象的业务字段 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `channels` | JSON | 否 | 未声明DB默认 | 授权渠道列表；数字人形象的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `copyright` | VARCHAR(512) | 是 | '' | 数字人权利声明；数字人形象的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'enabled' | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：'enabled'；规则：允许值：enabled, disabled | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `params_schema_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 参数schema版本；数字人形象的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `params_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `rights_status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 权利校验状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, valid, revoked, expired | — |
| `license_evidence_object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 许可证据对象清单标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `deleted_at` | DATETIME(6) | 是 | NULL | 软删除时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `avatar_id` |
| `uk_avatar_a0a1d0a` | UK | `tenant_id, avatar_id` |
| `idx_avatar_cb8412d` | IX | `tenant_id, library_id, created_at, avatar_id` |
| `idx_avatar_2693a13` | IX | `tenant_id, library_id` |
| `idx_avatar_83da68c` | IX | `tenant_id, license_evidence_object_id` |
| `idx_avatar_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_avatar_rel037` / REL-037 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_avatar_rel200` / REL-200 | `tenant_id, license_evidence_object_id` → [asset_object_manifest](asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_avatar_rel330` / REL-330 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-035 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-036 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- params_hash绑定params+schema版本，消费时将参数/许可快照写入run输入；不假定已有avatar历史表。
- 被活跃任务引用拒删/退役，参数修订不修改已确认生成输入；真实数字人引擎接入仍是待验证能力。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_brand_profile"></a>

## asset_brand_profile — 品牌档案

**表含义**：品牌语义节点的受控品牌规则；名称/层级由节点拥有。

**逻辑定义**：DBT-021；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行66）；**字段数**：17。

**生命周期**：品牌节点退役保护历史输入与引用，不执行旧解绑库语义。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`brand_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 品牌语义节点所属素材库；品牌不再是库的父级 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `brand_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 品牌语义节点ID；与business_node.node_id相同，profile一对一，不是第二品牌身份 | 赋值：复用已验证的品牌node_id；不另生成；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列；FK组成列 |
| `slogan` | VARCHAR(512) | 是 | '' | 品牌口号；品牌档案的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `tone_tags` | JSON | 否 | 未声明DB默认 | 品牌语气标签；品牌档案的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `target_audience` | VARCHAR(512) | 是 | '' | 品牌目标人群；品牌档案的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `banned_words` | JSON | 否 | 未声明DB默认 | 品牌禁用词对象{zh:[],en:[]}；分别中文子串与英文词边界；品牌档案字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `brand_colors` | JSON | 否 | 未声明DB默认 | 品牌颜色列表；品牌档案的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `font_spec` | LONGTEXT | 是 | 未声明DB默认 | 品牌字体规范；品牌档案的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `logo_rules` | JSON | 否 | 未声明DB默认 | Logo使用规则；品牌档案的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `auth_channels` | JSON | 否 | 未声明DB默认 | 品牌授权渠道；品牌档案的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `industry` | VARCHAR(512) | 是 | '' | 行业；品牌档案的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `deleted_at` | DATETIME(6) | 是 | NULL | 软删除时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `brand_id` |
| `uk_brand_profile_73710b6` | UK | `tenant_id, brand_id` |
| `uk_brand_profile_064dee1` | UK | `tenant_id, workspace_id, brand_id` |
| `idx_brand_profile_6071b37` | IX | `tenant_id, library_id, brand_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_brand_profile_rel320` / REL-320 | `tenant_id, library_id, brand_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-001 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-002 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- brand_id就是profile_kind=brand节点的node_id，一一对应，不维护第二独立品牌ID。品牌名称从business_node.display_name读取。
- product_views/price/scene迁产品profile；库不再反向挂brand_id。公司归属由当前祖先路径确定，历史输入保存原路径快照。
- 禁用词/颜色/Logo等固定在品牌profile；变更增加revision；停用节点不得抹掉历史脚本/成片中的规则与版本证据。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_business_hierarchy"></a>

## asset_business_hierarchy — 素材库业务层级状态

**表含义**：每库一个活动schema、树版本与授权版本的串行变更控制点。

**逻辑定义**：DBT-078；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行239）；**字段数**：13。

**生命周期**：库内管理，停用保护引用/历史。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`hierarchy_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可信租户标识；不是公司节点 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库；树不能跨库挂接 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `hierarchy_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 层级聚合标识 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK |
| `active_schema_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 当前唯一活动配置版本；初始化事务中可空，ready必须非空 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `tree_revision` | BIGINT UNSIGNED | 否 | 1 | 整库结构版本；节点增删/移动/类型调整/影响上下文的变更时递增 | 赋值：1；规则：本表规则及关联约束 | — |
| `authz_revision` | BIGINT UNSIGNED | 否 | 1 | 本库层级授权缓存版本；结构/停用变更递增 | 赋值：1；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 层级服务状态 | 赋值：无；由应用显式写入；规则：允许值：initializing, ready, maintenance, disabled | — |
| `max_depth` | SMALLINT UNSIGNED | 否 | 8 | 从根depth=0计算；初期设计上限8，不是无限层级 | 赋值：8；规则：本表规则及关联约束 | — |
| `max_nodes` | INT UNSIGNED | 否 | 10000 | 库内节点数量设计上限；超过拒绝而非静默截断 | 赋值：10000；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC更新时间；不可变记录保持创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 本行乐观锁版本；与库tree_revision不同 | 赋值：1；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `hierarchy_id` |
| `idx_business_hierarchy_2693a13` | IX | `tenant_id, library_id` |
| `uk_business_hierarchy_2693a13` | UK | `tenant_id, library_id` |
| `idx_business_hierarchy_b728274` | IX | `tenant_id, library_id, active_schema_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_business_hierarchy_rel304` / REL-304 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_business_hierarchy_rel310` / REL-310 | `tenant_id, library_id, active_schema_id` → [asset_hierarchy_schema](asset.md#asset_hierarchy_schema).`tenant_id, library_id, schema_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- UNIQUE(tenant,library)；所有结构写、影响scope的资源归属写和新活跃引用登记按同一层级根锁串行，再检查expected_tree_revision。
- active_schema必须同库且sealed；ready时恰有一根且所有在用节点符合配置。
- schema/树/授权版本变化与本域Outbox事件同事务；CFG031承接运行暂停，业务绑定仍MySQL权威；首期Nacos仅非敏感运行配置/SecretRef，不启命名。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_business_node"></a>

## asset_business_node — 公司品牌产品及通用业务节点

**表含义**：单父树的唯一归属事实；稳定ID不依赖深度/名称。

**逻辑定义**：DBT-079；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行37）；**字段数**：16。

**生命周期**：库内管理，停用保护引用/历史。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`node_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可信租户标识；不是公司节点 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库；树不能跨库挂接 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 稳定节点ID；改名/同库移动不换ID | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `parent_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 唯一父节点；仅library_root为空 | 赋值：NULL；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `node_type_code` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 活动schema中声明的稳定类型编码 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `display_name` | VARCHAR(255) | 是 | NULL | 非根名称；根显示库名且此列NULL | 赋值：NULL；规则：本表规则及关联约束 | — |
| `sibling_key` | VARCHAR(255) | 是 | NULL | 非根归一化同父展示名；根NULL | 赋值：NULL；规则：本表规则及关联约束 | UK组成列 |
| `root_slot` | TINYINT UNSIGNED | 未显式声明（生成列） | 生成：IF(parent_node_id IS NULL,1,NULL) / STORED | 生成列：parent_node_id为NULL时1，否则NULL | 赋值：GENERATED STORED：IF(parent_node_id IS NULL,1,NULL)；规则：本表规则及关联约束 | UK组成列 |
| `attributes` | JSON | 否 | 未声明DB默认 | JS-16：只存类型schema允许的扩展字段，不复制品牌/产品核心字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 节点状态；停用阻断新使用，历史不删除 | 赋值：无；由应用显式写入；规则：允许值：active, inactive, retired | — |
| `sort_order` | INT | 否 | 0 | 同父展示顺序；不影响授权 | 赋值：0；规则：本表规则及关联约束 | IX组成列 |
| `deleted_at` | DATETIME(6) | 是 | NULL | 软删时刻；引用/恢复/配置兼容校验后处理 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC更新时间；不可变记录保持创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 本行乐观锁版本；与库tree_revision不同 | 赋值：1；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `node_id` |
| `idx_business_node_2693a13` | IX | `tenant_id, library_id` |
| `uk_business_node_382ba0b` | UK | `tenant_id, library_id, node_id` |
| `uk_business_node_6b58d0d` | UK | `tenant_id, library_id, root_slot` |
| `uk_business_node_0958dcb` | UK | `tenant_id, library_id, parent_node_id, sibling_key` |
| `idx_business_node_ff816a4` | IX | `tenant_id, library_id, parent_node_id, sort_order, node_id` |
| `idx_business_node_2b7aeca` | IX | `tenant_id, library_id, parent_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_business_node_rel305` / REL-305 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_business_node_rel311` / REL-311 | `tenant_id, library_id, parent_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_business_node](asset.md#asset_business_node)（REL-311，`fk_asset_business_node_rel311`）；[asset_brand_profile](asset.md#asset_brand_profile)（REL-320，`fk_asset_brand_profile_rel320`）；[asset_business_node_closure](asset.md#asset_business_node_closure)（REL-312，`fk_asset_business_node_closure_rel312`）；[asset_business_node_closure](asset.md#asset_business_node_closure)（REL-313，`fk_asset_business_node_closure_rel313`）；[asset_category](asset.md#asset_category)（REL-323，`fk_asset_category_rel323`）；[asset_company_profile](asset.md#asset_company_profile)（REL-318，`fk_asset_company_profile_rel318`）；[asset_custom_field_def](asset.md#asset_custom_field_def)（REL-332，`fk_asset_custom_field_def_rel332`）；[asset_custom_field_value](asset.md#asset_custom_field_value)（REL-333，`fk_asset_custom_field_value_rel333`）；[asset_hierarchy_change](asset.md#asset_hierarchy_change)（REL-316，`fk_asset_hierarchy_change_rel316`）；[asset_index_version](asset.md#asset_index_version)（REL-362，`fk_asset_index_version_rel362`）；[asset_index_sync_task](asset.md#asset_index_sync_task)（REL-363，`fk_asset_index_sync_task_rel363`）；[asset_migration_record](asset.md#asset_migration_record)（REL-334，`fk_asset_migration_record_rel334`）；[asset_model_access_policy](asset.md#asset_model_access_policy)（REL-364，`fk_asset_model_access_policy_rel364`）；[asset_object_manifest](asset.md#asset_object_manifest)（REL-361，`fk_asset_object_manifest_rel361`）；[asset_avatar](asset.md#asset_avatar)（REL-330，`fk_asset_avatar_rel330`）；[asset_knowledge](asset.md#asset_knowledge)（REL-329，`fk_asset_knowledge_rel329`）；[asset_product_profile](asset.md#asset_product_profile)（REL-319，`fk_asset_product_profile_rel319`）；[asset_asset](asset.md#asset_asset)（REL-324，`fk_asset_asset_rel324`）；[asset_asset_version](asset.md#asset_asset_version)（REL-325，`fk_asset_asset_version_rel325`）；[asset_chunk](asset.md#asset_chunk)（REL-328，`fk_asset_chunk_rel328`）；[asset_stage_cache](asset.md#asset_stage_cache)（REL-327，`fk_asset_stage_cache_rel327`）；[asset_parse_task](asset.md#asset_parse_task)（REL-326，`fk_asset_parse_task_rel326`）；[asset_artifact](asset.md#asset_artifact)（REL-331，`fk_asset_artifact_rel331`）；[asset_export_file](asset.md#asset_export_file)（REL-335，`fk_asset_export_file_rel335`）；[asset_export_record](asset.md#asset_export_record)（REL-336，`fk_asset_export_record_rel336`）；[asset_ai_label_record](asset.md#asset_ai_label_record)（REL-342，`fk_asset_ai_label_record_rel342`）；[asset_asset_reference](asset.md#asset_asset_reference)（REL-360，`fk_asset_asset_reference_rel360`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- CHECK parent为NULL当且仅当type=library_root；root_slot唯一保证每库至多一根，ready业务事务保证至少一根；根不能移动/单独改名。
- `NodeView.asset_count` 是**查询期计算字段，不是本表列**：值为该节点**子树内**（闭包表 `descendant_node_id`，含自身 depth=0 自引用行）`asset_asset.deleted_at IS NULL` 的素材条数。口径必须与 AS-11 `business_node_id` 过滤严格一致，由闭包表一条聚合子查询得出，禁止改用"前端拉全库再按 business_node_id 等值分组"的第二口径；不得增加冗余计数列以免与素材表漂移。
- 父节点必须同库/同workspace；环检测、边白名单、深度/数量/停用父限制不能只靠FK，由锁定本库根的应用命令验证。
- UNIQUE(tenant,library,parent,sibling_key)用于非根名称，已退役名称不复用，防恢复歧义；同名不同父允许。
- profile_kind由活动schema的type_code决定，稳定值company/brand/product/generic；不是树深度。每个语义profile与节点一对一。
- 首期只允许同库单父树；跨库不直接改library_id，须授权复制/重绑定流程；多父归属不属于可配置变动范围。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_business_node_closure"></a>

## asset_business_node_closure — 业务节点祖先查询投影

**表含义**：由父指针派生的全祖先/自身关系，用于有界子树过滤。

**逻辑定义**：DBT-080；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行92）；**字段数**：7。

**生命周期**：库内管理，停用保护引用/历史。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`tenant_id, library_id, ancestor_node_id, descendant_node_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可信租户标识；不是公司节点 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库；树不能跨库挂接 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK；IX组成列；FK组成列 |
| `ancestor_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 祖先节点；含自身 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK；IX组成列；FK组成列 |
| `descendant_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 后代节点；含自身 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK；IX组成列；FK组成列 |
| `depth` | SMALLINT UNSIGNED | 否 | 未声明DB默认 | 祖先到后代边数；自身必须0 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 投影行建立时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `tenant_id, library_id, ancestor_node_id, descendant_node_id` |
| `idx_business_node_closure_2693a13` | IX | `tenant_id, library_id` |
| `idx_business_node_closure_27c153d` | IX | `tenant_id, library_id, ancestor_node_id` |
| `idx_business_node_closure_fe75ba9` | IX | `tenant_id, library_id, descendant_node_id` |
| `idx_business_node_closure_e62e272` | IX | `tenant_id, library_id, descendant_node_id, depth, ancestor_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_business_node_closure_rel306` / REL-306 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_business_node_closure_rel312` / REL-312 | `tenant_id, library_id, ancestor_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_business_node_closure_rel313` / REL-313 | `tenant_id, library_id, descendant_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- 复合PK为tenant_id/library_id/ancestor_node_id/descendant_node_id，tenant/library两列同样作为PK；包含每个节点的self行。
- parent_node_id是唯一权威；closure与父指针同一事务维护，没有另一个可独立切换的结构版本。
- 读hierarchy版本与closure在同一MySQL一致快照，缓存带tree/authz_revision；投影不一致进入maintenance拒绝新付费/发布，不能扩大到整库。
- 首期不维护materialized path作为第三真值，允许递归CTE仅用于审计/受控重建，不能读失败就无界递归。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_category"></a>

## asset_category — 素材分类与标签树

**表含义**：库内父子分类和项目标签ID来源。

**逻辑定义**：DBT-022；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行111）；**字段数**：15。

**生命周期**：展示引用摘除与主分类拒删按合同区分。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`category_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `category_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材分类与标签树主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `parent_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 父级分类标识；素材分类与标签树的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `name` | VARCHAR(255) | 否 | 未声明DB默认 | 名称；素材分类与标签树的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `type_hint` | VARCHAR(512) | 是 | '' | 素材类型提示；具体允许值见本行枚举规则 | 赋值：''；规则：允许值：, image, video, audio, logo, 3d | — |
| `sort_order` | BIGINT | 否 | 0 | 显示排序；素材分类与标签树的业务字段 | 赋值：0；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `depth` | SMALLINT UNSIGNED | 否 | 未声明DB默认 | 分类树深度；素材分类与标签树的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `path_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 分类路径修订号；素材分类与标签树的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `parent_scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 根分类与子分类归一父范围键；与parent_id一致，防根节点NULL唯一键失效 | 赋值：服务端生成root或parent:<category_id>；规则：本表规则及关联约束 | UK组成列 |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `category_id` |
| `uk_category_2493933` | UK | `tenant_id, category_id` |
| `idx_category_79d8020` | IX | `tenant_id, library_id, created_at, category_id` |
| `idx_category_2693a13` | IX | `tenant_id, library_id` |
| `uk_category_b98f05d` | UK | `tenant_id, library_id, category_id` |
| `idx_category_7055e77` | IX | `tenant_id, library_id, parent_id` |
| `uk_category_f4d7ef6` | UK | `tenant_id, library_id, parent_scope_key, name` |
| `idx_category_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_category_rel016` / REL-016 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_category_rel187` / REL-187 | `tenant_id, library_id, parent_id` → [asset_category](asset.md#asset_category).`tenant_id, library_id, category_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_category_rel323` / REL-323 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_category](asset.md#asset_category)（REL-187，`fk_asset_category_rel187`）；[asset_asset](asset.md#asset_asset)（REL-188，`fk_asset_asset_rel188`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-014 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-015 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- parent_scope_key=root或parent:<id>与parent_id一一一致；禁止同父/根同名、父子跨库、自引用和祖先循环。
- category主分类被素材使用/有子级时按本表规则拒删；仅project_tags展示引用可同事务摘除。检查和引用变更要防并发穿透，原事务外检查不能作范本。
- depth最大值是待确认产品参数，不擅自固定成4级；运行时受控防无界递归。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_chunk"></a>

## asset_chunk — 检索分块元数据

**表含义**：素材/知识分块、时间码、索引版本和向量点ID。

**逻辑定义**：DBT-023；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行723）；**字段数**：22。

**生命周期**：Qdrant只是索引，许可和范围须回查。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`chunk_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `chunk_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 检索分块元数据主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `source_type` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：asset, knowledge | — |
| `asset_uid` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 素材标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `knowledge_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 知识资料标识；参见本表关系/跨域引用约束 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `point_id` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 向量库点标识；检索分块元数据的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `start_ts` | DOUBLE | 是 | NULL | 媒体分块开始时间；检索分块元数据的业务字段；单位秒，起止边界/非负约束必须验证 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `end_ts` | DOUBLE | 是 | NULL | 媒体分块结束时间；检索分块元数据的业务字段；单位秒，起止边界/非负约束必须验证 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `text` | LONGTEXT | 是 | 未声明DB默认 | 分块文本；检索分块元数据的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `tags` | JSON | 否 | 未声明DB默认 | 手工标签；检索分块元数据的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `asset_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 素材版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `source_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 来源业务修订号；检索分块元数据的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `index_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 文本或视觉索引版本标识；参见本表关系/跨域引用约束 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `embedding_model_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 检索向量模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `tokenizer_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 分词器版本；检索分块元数据的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `chunk_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `chunk_id` |
| `uk_chunk_b9cf5d9` | UK | `tenant_id, chunk_id` |
| `idx_chunk_ed7860e` | IX | `tenant_id, library_id, created_at, chunk_id` |
| `idx_chunk_2693a13` | IX | `tenant_id, library_id` |
| `idx_chunk_5574946` | IX | `tenant_id, asset_uid, asset_version_id` |
| `idx_chunk_5d1497d` | IX | `tenant_id, library_id, knowledge_id` |
| `idx_chunk_30ea7da` | IX | `tenant_id, index_version_id` |
| `uk_chunk_56717a0` | UK | `tenant_id, index_version_id, point_id` |
| `idx_chunk_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_chunk_rel031` / REL-031 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_chunk_rel196` / REL-196 | `tenant_id, library_id, knowledge_id` → [asset_knowledge](asset.md#asset_knowledge).`tenant_id, library_id, knowledge_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_chunk_rel197` / REL-197 | `tenant_id, index_version_id` → [asset_index_version](asset.md#asset_index_version).`tenant_id, index_version_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_chunk_rel328` / REL-328 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_chunk_rel195` / REL-195 | `tenant_id, asset_uid, asset_version_id` → [asset_asset_version](asset.md#asset_asset_version).`tenant_id, asset_id, version_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：批内延迟ALTER |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-029 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-030 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-263 | `embedding_model_version_id` → [ai_model_version](ai.md#ai_model_version).`model_version_id` | N:1 |

### 应用规则与保留边界

- source_type=asset时asset_uid/asset_version_id非空且knowledge_id为空；knowledge时knowledge_id非空且asset键为空。CHECK显式使用IS NULL/IS NOT NULL，避免三值逻辑漏洞。
- start_ts/end_ts仅媒体分块有值且0<=start<end<=素材时长；文本分块两者NULL。
- 不在MySQL存实时向量embedding列；point_id/index_version/model_version和原文hash解释Qdrant索引，丢索引可重建。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_company_profile"></a>

## asset_company_profile — 公司节点业务资料

**表含义**：company语义节点的公司资料；不是安全租户。

**逻辑定义**：DBT-082；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行141）；**字段数**：11。

**生命周期**：库内管理，停用保护引用/历史。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`node_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可信租户标识；不是公司节点 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库；树不能跨库挂接 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | company节点ID，与business_node一对一 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK；IX组成列；FK组成列 |
| `legal_name` | VARCHAR(255) | 是 | NULL | 公司正式名称；展示名从节点读取 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `description` | LONGTEXT | 是 | 未声明DB默认 | 公司业务说明 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `industry` | VARCHAR(128) | 是 | NULL | 行业分类 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `website` | VARCHAR(1024) | 是 | NULL | 展示用网址；不赋予自动抓取权限 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC更新时间；不可变记录保持创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 本行乐观锁版本；与库tree_revision不同 | 赋值：1；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `node_id` |
| `idx_company_profile_2693a13` | IX | `tenant_id, library_id` |
| `idx_company_profile_382ba0b` | IX | `tenant_id, library_id, node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_company_profile_rel308` / REL-308 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_company_profile_rel318` / REL-318 | `tenant_id, library_id, node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- profile_kind必须company；只拥有公司资料，不替代tenant/workspace/membership。
- 产品/品牌归属通过节点祖先路径解析；不能用公司名称识别或跨租户复用ID。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_configuration_binding"></a>

## asset_configuration_binding — 受控配置生效绑定及版本守卫（asset 实例）

**表含义**：每owner/key/scope一行，锁定分配草稿序号与当前活动版本。

**逻辑定义**：DBT-088；**所属模块**：asset；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行810）；**字段数**：16。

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
| `idx_asset_configuration_binding_e161724` | IX | `owner_code, config_key, scope_key` |
| `uk_asset_configuration_binding_e161724` | UK | `owner_code, config_key, scope_key` |
| `idx_asset_configuration_binding_3e31b71` | IX | `owner_code, config_key, scope_key, active_version_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_configuration_binding_rel394` / REL-394 | `owner_code, config_key, scope_key, active_version_id` → [asset_configuration_version](asset.md#asset_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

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


<a id="asset_configuration_version"></a>

## asset_configuration_version — 受控配置文档版本（asset 实例）

**表含义**：仅承载无既有专属实体的配置项，不复制价格/模型/Prompt/业务树真值。

**逻辑定义**：DBT-087；**所属模块**：asset；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行781）；**字段数**：21。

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
| `idx_asset_configuration_version_e161724` | IX | `owner_code, config_key, scope_key` |
| `uk_asset_configuration_version_106c04f` | UK | `owner_code, config_key, scope_key, version_no` |
| `uk_asset_configuration_version_263ea5c` | UK | `owner_code, config_key, scope_key, config_version_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[asset_configuration_binding](asset.md#asset_configuration_binding)（REL-394，`fk_asset_configuration_binding_rel394`）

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


<a id="asset_custom_field_def"></a>

## asset_custom_field_def — 自定义字段定义

**表含义**：库内白名单字段的稳定field_id当前定义头；definition_version为语义版本，revision为CAS行修订。历史解释由使用时快照承担，精确AS23见31§28。

**逻辑定义**：DBT-024；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行161）；**字段数**：14。

**生命周期**：停用保留旧版本解释能力。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`field_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `field_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 自定义字段定义主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `field_name` | VARCHAR(255) | 否 | 未声明DB默认 | 自定义字段名称；自定义字段定义的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `field_type` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 自定义字段类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：string, number, multi, date, longtext | — |
| `required` | TINYINT(1) | 否 | 0 | 是否必填；自定义字段定义的业务字段 | 赋值：0；规则：只能0或1 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `definition_version` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 字段定义版本；自定义字段定义的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `validation_schema` | JSON | 否 | 未声明DB默认 | 字段值验证schema；自定义字段定义的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：enabled, disabled | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `field_id` |
| `uk_custom_field_def_6ba0b12` | UK | `tenant_id, field_id` |
| `idx_custom_field_def_cb6fbe8` | IX | `tenant_id, library_id, created_at, field_id` |
| `idx_custom_field_def_2693a13` | IX | `tenant_id, library_id` |
| `uk_custom_field_def_112d21b` | UK | `tenant_id, library_id, field_id` |
| `uk_custom_field_def_cb29873` | UK | `tenant_id, library_id, field_name, definition_version` |
| `idx_custom_field_def_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_custom_field_def_rel043` / REL-043 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_custom_field_def_rel332` / REL-332 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_custom_field_value](asset.md#asset_custom_field_value)（REL-209，`fk_asset_custom_field_value_rel209`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-041 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-042 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- field_type支持string/number/multi/date/longtext，validation_schema限制长度/枚举/单位，不接受可执行表达式。
- AS23在asset_library根→稳定field_id头锁序内更新，If-Match比较行revision；语义变化升definition_version和revision，仅启停升revision，同值不升。库内当前规范名不得撞另一逻辑字段，既有名称/版本唯一索引不是当前根选择算法；禁止无锁MAX+1/每次PATCH新field_id。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_custom_field_value"></a>

## asset_custom_field_value — 自定义字段值

**表含义**：定义版本下的业务参数值；外域仅授权命令写。

**逻辑定义**：DBT-025；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行188）；**字段数**：16。

**生命周期**：随业务快照保留，不允许任意跨域owner写入。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`value_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `field_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 资产域自定义字段定义标识 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `owner_type` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务对象类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：plan | UK组成列 |
| `owner_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 按owner_type解释的业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `field_value` | JSON | 否 | 未声明DB默认 | 按定义类型编码的JSON值；自定义字段值的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `value_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 自定义字段值主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `definition_version` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 字段定义版本；自定义字段值的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `owner_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务拥有模块；自定义字段值的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `owner_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 业务对象版本；自定义字段值的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `definition_snapshot` | JSON | 否 | 未声明DB默认 | 填值时字段名/类型/required/验证schema/定义版本完整快照，旧定义修改后仍可解释历史值 | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `value_id` |
| `uk_custom_field_value_1ec3963` | UK | `tenant_id, value_id` |
| `idx_custom_field_value_6c8ae44` | IX | `tenant_id, library_id, created_at, value_id` |
| `idx_custom_field_value_2693a13` | IX | `tenant_id, library_id` |
| `idx_custom_field_value_112d21b` | IX | `tenant_id, library_id, field_id` |
| `uk_custom_field_value_ee9e804` | UK | `tenant_id, field_id, definition_version, owner_service, owner_type, owner_id, owner_revision` |
| `idx_custom_field_value_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_custom_field_value_rel046` / REL-046 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_custom_field_value_rel209` / REL-209 | `tenant_id, library_id, field_id` → [asset_custom_field_def](asset.md#asset_custom_field_def).`tenant_id, library_id, field_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_custom_field_value_rel333` / REL-333 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-044 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-045 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- 当前owner_type只支持plan；其他类型须另批准schema/权限合同，不能凭任意owner_id直写其他域。
- field_value按使用时definition_snapshot解释，只存对应typed JSON值；已有definition_snapshot列存{schema_version:'custom-field-definition.v1',field_id,definition_version,field_name,field_type,required,validation_schema}，与本行ID/版本一致。跨模块CustomFieldValueV1投影才组合{schema_version,definition_snapshot,value}，不把整投影塞field_value重复存快照。旧自由文本先按类型受控转换，不直接parse空串或用当前定义猜旧值。
- 字段定义主档可按版本更新；历史值由definition_snapshot解释，不把旧definition_version强外键到不断更新的当前定义。更新定义前冻结被使用的验证快照，未知旧类型进入迁移错误清单。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_dead_letter"></a>

## asset_dead_letter — 本域死信（asset 实例）

**表含义**：投递/任务失败后的安全重放证据与审批命令。

**逻辑定义**：DBT-068；**所属模块**：asset；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行835）；**字段数**：27。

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
| `idx_asset_dead_letter_03c2356` | IX | `tenant_id, library_id, created_at, dead_id` |
| `uk_asset_dead_letter_412e759` | UK | `scope_key, source_service, consumer_name, source_message_id` |
| `idx_asset_dead_letter_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="asset_export_file"></a>

## asset_export_file — 导出文件

**表含义**：导出对象、格式、来源修订和有效期。

**逻辑定义**：DBT-026；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行543）；**字段数**：20。

**生命周期**：授权复核后签名下载，不存永久私有URL。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`export_file_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `export_file_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 导出文件主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `biz_type` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 导出来源业务类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：plan, asset, content, viral | — |
| `biz_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 按biz_type和source_service解释的来源业务标识 | 赋值：无；应用显式写入；规则：本表规则及关联约束 | — |
| `format` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 文件格式；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：docx, xlsx, mp4, jpg, txt, csv, zip | — |
| `file_key` | VARCHAR(1024) | 否 | 未声明DB默认 | 稳定对象键投影；导出文件的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `size_bytes` | BIGINT | 否 | 0 | 对象大小；导出文件的业务字段；单位byte，必须非负 | 赋值：0；规则：非负；业务序号/版本从1开始 | — |
| `ai_label` | TINYINT(1) | 否 | 0 | 是否包含AI生成标识；导出文件的业务字段 | 赋值：0；规则：只能0或1 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 对象存储清单标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `source_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源业务拥有模块的规范编码，必须来自认证事件信封而非用户字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `source_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 来源业务修订号；导出文件的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `workflow_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `expires_at` | DATETIME(6) | 是 | NULL | 过期时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `license_snapshot` | JSON | 否 | 未声明DB默认 | 使用时许可快照；导出文件的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `export_file_id` |
| `uk_export_file_092fad5` | UK | `tenant_id, export_file_id` |
| `idx_export_file_60d3eae` | IX | `tenant_id, library_id, created_at, export_file_id` |
| `idx_export_file_2693a13` | IX | `tenant_id, library_id` |
| `idx_export_file_a084be3` | IX | `tenant_id, object_id` |
| `idx_export_file_9acb10f` | IX | `tenant_id, workflow_run_id` |
| `idx_export_file_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_export_file_rel285` / REL-285 | `tenant_id, workflow_run_id` → [asset_workflow_run](asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_asset_export_file_rel052` / REL-052 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_export_file_rel203` / REL-203 | `tenant_id, object_id` → [asset_object_manifest](asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_export_file_rel335` / REL-335 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_export_record](asset.md#asset_export_record)（REL-213，`fk_asset_export_record_rel213`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-050 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-051 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- format白名单与实际MIME、下载文件扩展名一致，签名过期重新鉴权；expires_at不应删除未过保留期的业务证据。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_export_record"></a>

## asset_export_record — 导出操作记录

**表含义**：请求人/来源版本/授权快照与文件关联。

**逻辑定义**：DBT-027；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行575）；**字段数**：18。

**生命周期**：不可变操作证据，物理对象可到期。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`record_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `record_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 导出操作记录主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `content_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 规划域日历内容条目标识，不是成片ID；跨服务时为逻辑引用 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `artifact_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 最终产物标识；参见本表关系/跨域引用约束 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `formats` | JSON | 否 | 未声明DB默认 | 请求的导出格式集合；导出操作记录的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `ai_label` | TINYINT(1) | 否 | 1 | 是否包含AI生成标识；导出操作记录的业务字段 | 赋值：1；规则：只能0或1 | — |
| `operator` | VARCHAR(512) | 否 | 未声明DB默认 | 操作账号标识；导出操作记录的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `export_file_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 导出文件标识；参见本表关系/跨域引用约束 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `source_snapshot` | JSON | 否 | 未声明DB默认 | 固定的输入来源快照；导出操作记录的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `authorization_snapshot` | JSON | 否 | 未声明DB默认 | 操作时授权快照；导出操作记录的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：requested, preparing, ready, failed, expired, revoked | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `record_id` |
| `uk_export_record_41537f7` | UK | `tenant_id, record_id` |
| `idx_export_record_e68f237` | IX | `tenant_id, library_id, created_at, record_id` |
| `idx_export_record_2693a13` | IX | `tenant_id, library_id` |
| `idx_export_record_e9c5dce` | IX | `tenant_id, artifact_id` |
| `idx_export_record_092fad5` | IX | `tenant_id, export_file_id` |
| `uk_export_record_edcad8c` | UK | `tenant_id, command_id` |
| `idx_export_record_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_export_record_rel212` / REL-212 | `tenant_id, artifact_id` → [asset_artifact](asset.md#asset_artifact).`tenant_id, artifact_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_asset_export_record_rel213` / REL-213 | `tenant_id, export_file_id` → [asset_export_file](asset.md#asset_export_file).`tenant_id, export_file_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_asset_export_record_rel055` / REL-055 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_export_record_rel336` / REL-336 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-053 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-054 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- 同一命令只记一次请求结果，文件暂未完成时export_file_id可空，ready后必须关联实际对象。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_hierarchy_change"></a>

## asset_hierarchy_change — 层级变更不可变审计

**表含义**：预检后原子应用的结构/配置变更与逆向变更证据。

**逻辑定义**：DBT-081；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行262）；**字段数**：16。

**生命周期**：最小审计证据按保留政策，不随目录软删。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`change_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可信租户标识；不是公司节点 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库；树不能跨库挂接 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `change_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 变更标识 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 已授权幂等命令标识 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `operation` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 白名单变更动作 | 赋值：无；由应用显式写入；规则：允许值：create_node, rename_node, move_node, retire_node, restore_node, activate_schema, update_profile | — |
| `target_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目标节点；schema激活对应库根 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `before_tree_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 预检与提交所依据的旧树版本 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `after_tree_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 应用后版本；影响结构/上下文时必须增加 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `before_schema_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 变更前配置版本 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `after_schema_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 变更后配置版本 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `change_body` | JSON | 否 | 未声明DB默认 | JS-16：最小变更前后、影响集/hash、审批/权限版本与重建水位 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `inverse_of_change_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 补偿变更引用原变更；不覆盖原行 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `actor_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受权操作者；逻辑引用account身份 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `trace_id` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 追踪ID | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `applied_at` | DATETIME(6) | 否 | 未声明DB默认 | 原子提交时刻 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `change_id` |
| `idx_hierarchy_change_2693a13` | IX | `tenant_id, library_id` |
| `idx_hierarchy_change_b24294f` | IX | `tenant_id, library_id, before_schema_id` |
| `idx_hierarchy_change_c37e45a` | IX | `tenant_id, library_id, after_schema_id` |
| `idx_hierarchy_change_2de9f28` | IX | `tenant_id, library_id, target_node_id` |
| `idx_hierarchy_change_2d23601` | IX | `tenant_id, library_id, inverse_of_change_id` |
| `uk_hierarchy_change_ac2bdde` | UK | `tenant_id, library_id, change_id` |
| `uk_hierarchy_change_9e4830e` | UK | `tenant_id, library_id, command_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_hierarchy_change_rel307` / REL-307 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_hierarchy_change_rel314` / REL-314 | `tenant_id, library_id, before_schema_id` → [asset_hierarchy_schema](asset.md#asset_hierarchy_schema).`tenant_id, library_id, schema_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_hierarchy_change_rel315` / REL-315 | `tenant_id, library_id, after_schema_id` → [asset_hierarchy_schema](asset.md#asset_hierarchy_schema).`tenant_id, library_id, schema_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_hierarchy_change_rel316` / REL-316 | `tenant_id, library_id, target_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_hierarchy_change_rel317` / REL-317 | `tenant_id, library_id, inverse_of_change_id` → [asset_hierarchy_change](asset.md#asset_hierarchy_change).`tenant_id, library_id, change_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_hierarchy_change](asset.md#asset_hierarchy_change)（REL-317，`fk_asset_hierarchy_change_rel317`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- 只记录已提交变更，失败拒绝记安全审计；dry-run返回签名preview token和hash，有效10分钟，不等于授权或落库成功。
- 实际提交重新检查权限/输入hash/tree/authz版本、环、影响集、活跃引用和限额；相同command_id结果幂等。
- 回退是当前版本上的新受控变更，不能直接恢复旧数据库覆盖新账本；历史变更只追加、不物理删。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_hierarchy_schema"></a>

## asset_hierarchy_schema — 不可变业务层级配置

**表含义**：库内节点类型、允许父子边、表单与上下文解析规则版本。

**逻辑定义**：DBT-077；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行218）；**字段数**：12。

**生命周期**：库内管理，停用保护引用/历史。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`schema_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可信租户标识；不是公司节点 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库；树不能跨库挂接 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `schema_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 层级配置版本标识 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `version_no` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 库内递增配置版本号 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 配置状态 | 赋值：无；由应用显式写入；规则：允许值：draft, sealed, retired | — |
| `definition` | JSON | 否 | 未声明DB默认 | JS-16：受控节点类型/边/表单/语义profile和上下文规则 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `definition_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范化definition的SHA256 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `sealed_at` | DATETIME(6) | 是 | NULL | 封版时间；sealed后definition不可改 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC更新时间；不可变记录保持创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 本行乐观锁版本；与库tree_revision不同 | 赋值：1；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `schema_id` |
| `idx_hierarchy_schema_2693a13` | IX | `tenant_id, library_id` |
| `uk_hierarchy_schema_4ef906a` | UK | `tenant_id, library_id, version_no` |
| `uk_hierarchy_schema_9fc6c0e` | UK | `tenant_id, library_id, schema_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_hierarchy_schema_rel303` / REL-303 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_business_hierarchy](asset.md#asset_business_hierarchy)（REL-310，`fk_asset_business_hierarchy_rel310`）；[asset_hierarchy_change](asset.md#asset_hierarchy_change)（REL-314，`fk_asset_hierarchy_change_rel314`）；[asset_hierarchy_change](asset.md#asset_hierarchy_change)（REL-315，`fk_asset_hierarchy_change_rel315`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- 库内UNIQUE版本；是否活动只由business_hierarchy.active_schema_id决定，sealed不等于active，避免双活动真值。
- 默认根→company→brand→product；可增加generic中间类型/改变允许边/标签，已有type_code的profile_kind不可原地改义。
- 配置仅受限JSON，不接受JS/Python/SQL/模板求值、远程$ref、自定义regex、工具或外部URL；服务端再次验证。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_idempotency_record"></a>

## asset_idempotency_record — 命令幂等记录（asset 实例）

**表含义**：请求hash与结果/unknown，防API重试重复副作用。

**逻辑定义**：DBT-069；**所属模块**：asset；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行870）；**字段数**：18。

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
| `uk_asset_idempotency_record_a7ba3e7` | UK | `scope_key, caller_service, operation, key_hash` |
| `idx_asset_idempotency_record_d9a78ec` | IX | `status, lease_until` |
| `idx_asset_idempotency_record_2d21d1c` | IX | `expires_at` |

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


<a id="asset_inbox_receipt"></a>

## asset_inbox_receipt — 消费去重回执（asset 实例）

**表含义**：本域消费事件与业务改动同事务去重。

**逻辑定义**：DBT-070；**所属模块**：asset；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行896）；**字段数**：14。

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
| `uk_asset_inbox_receipt_7899add` | UK | `scope_key, source_service, consumer_name, event_id` |
| `idx_asset_inbox_receipt_04554ae` | IX | `status, created_at` |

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


<a id="asset_index_sync_task"></a>

## asset_index_sync_task — 索引同步任务

**表含义**：来源修订到指定索引的幂等更新/删除/撤权。

**逻辑定义**：DBT-028；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行330）；**字段数**：20。

**生命周期**：旧事件不得复活已删除/撤权数据。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`sync_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `sync_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 索引同步任务主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `index_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 文本或视觉索引版本标识；参见本表关系/跨域引用约束 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `source_type` | VARCHAR(32) | 否 | 未声明DB默认 | 来源类型；索引同步任务的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `source_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `source_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 来源业务修订号；索引同步任务的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `operation` | VARCHAR(16) | 否 | 未声明DB默认 | 操作类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：upsert, delete, revoke | UK组成列 |
| `event_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 客户产品埋点标识；参见本表关系/跨域引用约束 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, running, succeeded, failed, dead | IX组成列 |
| `attempts` | INT UNSIGNED | 否 | 未声明DB默认 | 投递或处理尝试次数；索引同步任务的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `next_attempt_at` | DATETIME(6) | 否 | 未声明DB默认 | 下次重试时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `error_code` | VARCHAR(32) | 是 | NULL | 标准错误码；索引同步任务的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |
| `target_tree_revision` | BIGINT UNSIGNED | 否 | 0 | 本次层级投影任务固定的目标树版本；不追随最新值覆盖 | 赋值：0；规则：与本库business_hierarchy.tree_revision对应；按已提交事件单调更新，不能提前确认或用素材摄入水位替代 | — |
| `applied_tree_revision` | BIGINT UNSIGNED | 是 | NULL | 本任务实际已应用并核对的树版本；未确认前NULL | 赋值：NULL；规则：与本库business_hierarchy.tree_revision对应；按已提交事件单调更新，不能提前确认或用素材摄入水位替代 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `sync_id` |
| `uk_index_sync_task_86f769b` | UK | `tenant_id, sync_id` |
| `idx_index_sync_task_ea456ad` | IX | `tenant_id, library_id, created_at, sync_id` |
| `uk_index_sync_task_1b3a4e6` | UK | `tenant_id, index_version_id, source_type, source_id, source_revision, operation` |
| `idx_index_sync_task_9df0797` | IX | `status, next_attempt_at` |
| `idx_index_sync_task_2693a13` | IX | `tenant_id, library_id` |
| `idx_index_sync_task_30ea7da` | IX | `tenant_id, index_version_id` |
| `idx_index_sync_task_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_index_sync_task_rel146` / REL-146 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_index_sync_task_rel216` / REL-216 | `tenant_id, index_version_id` → [asset_index_version](asset.md#asset_index_version).`tenant_id, index_version_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_index_sync_task_rel363` / REL-363 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-144 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-145 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- 按index/source/revision/operation幂等；旧修订不能覆盖新水位，删除/撤权在权威查询先阻断，晚到upsert不能复活可见性。
- 外部索引写重复可接受，状态完成仍按revision CAS；失败可重建，不得将索引写入视为授权通过。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_index_version"></a>

## asset_index_version — 文本或视觉索引版本

**表含义**：单模型向量空间、维度/度量/水位与活动alias。

**逻辑定义**：DBT-029；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行295）；**字段数**：22。

**生命周期**：新建验证切换，旧索引观察后退役。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`index_version_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `index_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 文本或视觉索引版本主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `index_kind` | VARCHAR(32) | 否 | 未声明DB默认 | 向量索引类别；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：text, visual | UK组成列；IX组成列 |
| `collection_alias` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 逻辑索引别名；文本或视觉索引版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `physical_collection` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 物理向量集合名称；文本或视觉索引版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `embedding_model_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 检索向量模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `dimensions` | INT UNSIGNED | 否 | 未声明DB默认 | 向量维度；文本或视觉索引版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `distance_metric` | VARCHAR(24) | 否 | 未声明DB默认 | 向量距离度量；文本或视觉索引版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `tokenizer_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 分词器版本；文本或视觉索引版本的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：building, validating, active, retired, failed | IX组成列 |
| `source_watermark` | VARCHAR(255) | 是 | NULL | 来源同步水位；文本或视觉索引版本的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `activated_at` | DATETIME(6) | 是 | NULL | 版本激活时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受控工作空间/素材库范围键：workspace:<id>或library:<id>，不得由客户端任意指定 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `active_alias` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 活动索引唯一槽；配合tenant/scope_key/index_kind唯一，非客户端写入 | 赋值：生成列；status=active时为collection_alias，否则NULL；规则：本表规则及关联约束 | UK组成列 |
| `index_config` | JSON | 否 | 未声明DB默认 | 不可变索引配置快照：命名dense/sparse向量、BM25/分词器及版本、RRF参数、过滤payload索引与配置schema_version | 赋值：无；由应用显式写入；规则：按JS-15版本化结构验证；不得混入其他维度或模型的向量；禁止Secret/执行代码 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |
| `hierarchy_projection_revision` | BIGINT UNSIGNED | 否 | 0 | 已完成业务节点授权/祖先投影的树版本；0表示尚未追平 | 赋值：0；规则：与本库business_hierarchy.tree_revision对应；按已提交事件单调更新，不能提前确认或用素材摄入水位替代 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `index_version_id` |
| `uk_index_version_30ea7da` | UK | `tenant_id, index_version_id` |
| `idx_index_version_93c57df` | IX | `tenant_id, library_id, created_at, index_version_id` |
| `idx_index_version_096665d` | IX | `tenant_id, library_id, index_kind, status` |
| `idx_index_version_2693a13` | IX | `tenant_id, library_id` |
| `uk_index_version_4445ba4` | UK | `tenant_id, scope_key, index_kind, active_alias` |
| `idx_index_version_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_index_version_rel143` / REL-143 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_index_version_rel362` / REL-362 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_index_sync_task](asset.md#asset_index_sync_task)（REL-216，`fk_asset_index_sync_task_rel216`）；[asset_chunk](asset.md#asset_chunk)（REL-197，`fk_asset_chunk_rel197`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-141 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-142 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-280 | `embedding_model_version_id` → [ai_model_version](ai.md#ai_model_version).`model_version_id` | N:1 |

### 应用规则与保留边界

- index_kind只允许text/visual，embedding_model_version_id对应一个向量空间；hybrid是跨文本/视觉/关键词RRF检索计划，不把异维向量混一集合。
- active_alias仅status=active非空，UNIQUE(tenant,scope_key,index_kind,active_alias)和事务切换保证一个活动版本。dimensions/metric必须与真实集合一致。
- index_config与模型版本/维度/度量共同固定该索引版本；配置变化新建版本，不就地覆盖活动集合的语义。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- collection payload必须含business_node_id；可选祖先列表只是同版本加速投影，最终授权依赖当前MySQL路径。路径变更未追平水位时不得放宽过滤，首期阻断受影响检索/新使用。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_knowledge"></a>

## asset_knowledge — 知识资料

**表含义**：文本/对象来源、许可和解析/索引版本入口。

**逻辑定义**：DBT-030；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行499）；**字段数**：24。

**生命周期**：保留输入快照；删除先阻断检索/新引用。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`knowledge_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `knowledge_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 知识资料主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `title` | VARCHAR(255) | 否 | 未声明DB默认 | 标题；知识资料的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `source_type` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'other' | 来源类型；具体允许值见本行枚举规则 | 赋值：'other'；规则：允许值：book, marketing_psychology, other | — |
| `content` | LONGTEXT | 否 | 未声明DB默认 | 资料正文；知识资料的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `content_key` | VARCHAR(1024) | 是 | '' | 资料正文对象键；知识资料的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `parse_status` | VARCHAR(512) | 否 | 'parsing' | 解析业务状态；具体允许值见本行枚举规则 | 赋值：'parsing'；规则：允许值：parsing, success, failed | — |
| `tags` | JSON | 否 | 未声明DB默认 | 手工标签；知识资料的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `error_code` | VARCHAR(512) | 是 | '' | 标准错误码；知识资料的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `source_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 来源业务修订号；知识资料的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `source_hash` | BINARY(32) | 否 | 未声明DB默认 | 来源原始内容指纹；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 对象存储清单标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `license_evidence_object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 许可证据对象清单标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `license_snapshot` | JSON | 否 | 未声明DB默认 | 使用时许可快照；知识资料的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `rights_status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 权利校验状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, valid, revoked, expired | — |
| `deleted_at` | DATETIME(6) | 是 | NULL | 软删除时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `workflow_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `index_status` | VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 检索可用状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, indexing, searchable, degraded, failed, revoked | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `knowledge_id` |
| `uk_knowledge_f8d9b84` | UK | `tenant_id, knowledge_id` |
| `idx_knowledge_ae84882` | IX | `tenant_id, library_id, created_at, knowledge_id` |
| `idx_knowledge_2693a13` | IX | `tenant_id, library_id` |
| `uk_knowledge_5d1497d` | UK | `tenant_id, library_id, knowledge_id` |
| `idx_knowledge_a084be3` | IX | `tenant_id, object_id` |
| `idx_knowledge_83da68c` | IX | `tenant_id, license_evidence_object_id` |
| `idx_knowledge_9acb10f` | IX | `tenant_id, workflow_run_id` |
| `idx_knowledge_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_knowledge_rel034` / REL-034 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_knowledge_rel198` / REL-198 | `tenant_id, object_id` → [asset_object_manifest](asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_knowledge_rel199` / REL-199 | `tenant_id, license_evidence_object_id` → [asset_object_manifest](asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_knowledge_rel329` / REL-329 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_knowledge_rel284` / REL-284 | `tenant_id, workflow_run_id` → [asset_workflow_run](asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_chunk](asset.md#asset_chunk)（REL-196，`fk_asset_chunk_rel196`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-032 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-033 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- 正文自由文本content及私有对象都受版权/大小/类型策略校验，source_revision增加后旧消费者仍保输入快照。
- 权利声明不是授权事实；rights_status及证据由受控流程确认。删除先撤检索/新引用，再按保留期清理。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_library"></a>

## asset_library — 素材库与界面项目

**表含义**：容纳多公司/多品牌/多产品业务树的素材与创作安全边界，不同于workspace；不是单品牌子库。

**逻辑定义**：DBT-031；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行18）；**字段数**：11。

**生命周期**：停用先阻断新增，历史可追溯。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`library_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库与界面项目主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_name` | VARCHAR(255) | 否 | 未声明DB默认 | 界面项目及素材库名称；素材库与界面项目的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `description` | LONGTEXT | 是 | 未声明DB默认 | 说明；素材库与界面项目的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'enabled' | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：'enabled'；规则：允许值：enabled, disabled | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `deleted_at` | DATETIME(6) | 是 | NULL | 软删除时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `active_name` | VARCHAR(255) | 是 | 未声明DB默认 | 活动名称唯一性槽，删除后NULL；不是客户端可写字段 | 赋值：生成列；deleted_at为空时为规范化名称，否则NULL；规则：本表规则及关联约束 | UK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `library_id` |
| `uk_library_2693a13` | UK | `tenant_id, library_id` |
| `idx_library_workspace_created` | IX | `tenant_id, workspace_id, created_at, library_id` |
| `uk_library_18974d8` | UK | `tenant_id, workspace_id, active_name` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[asset_business_node](asset.md#asset_business_node)（REL-305，`fk_asset_business_node_rel305`）；[asset_business_node_closure](asset.md#asset_business_node_closure)（REL-306，`fk_asset_business_node_closure_rel306`）；[asset_category](asset.md#asset_category)（REL-016，`fk_asset_category_rel016`）；[asset_company_profile](asset.md#asset_company_profile)（REL-308，`fk_asset_company_profile_rel308`）；[asset_custom_field_def](asset.md#asset_custom_field_def)（REL-043，`fk_asset_custom_field_def_rel043`）；[asset_custom_field_value](asset.md#asset_custom_field_value)（REL-046，`fk_asset_custom_field_value_rel046`）；[asset_hierarchy_schema](asset.md#asset_hierarchy_schema)（REL-303，`fk_asset_hierarchy_schema_rel303`）；[asset_business_hierarchy](asset.md#asset_business_hierarchy)（REL-304，`fk_asset_business_hierarchy_rel304`）；[asset_hierarchy_change](asset.md#asset_hierarchy_change)（REL-307，`fk_asset_hierarchy_change_rel307`）；[asset_index_version](asset.md#asset_index_version)（REL-143，`fk_asset_index_version_rel143`）；[asset_index_sync_task](asset.md#asset_index_sync_task)（REL-146，`fk_asset_index_sync_task_rel146`）；[asset_migration_record](asset.md#asset_migration_record)（REL-049，`fk_asset_migration_record_rel049`）；[asset_migration_record](asset.md#asset_migration_record)（REL-210，`fk_asset_migration_record_rel210`）；[asset_migration_record](asset.md#asset_migration_record)（REL-211，`fk_asset_migration_record_rel211`）；[asset_model_access_policy](asset.md#asset_model_access_policy)（REL-149，`fk_asset_model_access_policy_rel149`）；[asset_object_manifest](asset.md#asset_object_manifest)（REL-140，`fk_asset_object_manifest_rel140`）；[asset_avatar](asset.md#asset_avatar)（REL-037，`fk_asset_avatar_rel037`）；[asset_knowledge](asset.md#asset_knowledge)（REL-034，`fk_asset_knowledge_rel034`）；[asset_product_profile](asset.md#asset_product_profile)（REL-309，`fk_asset_product_profile_rel309`）；[asset_asset](asset.md#asset_asset)（REL-019，`fk_asset_asset_rel019`）；[asset_asset_version](asset.md#asset_asset_version)（REL-022，`fk_asset_asset_version_rel022`）；[asset_chunk](asset.md#asset_chunk)（REL-031，`fk_asset_chunk_rel031`）；[asset_stage_cache](asset.md#asset_stage_cache)（REL-028，`fk_asset_stage_cache_rel028`）；[asset_parse_task](asset.md#asset_parse_task)（REL-025，`fk_asset_parse_task_rel025`）；[asset_artifact](asset.md#asset_artifact)（REL-040，`fk_asset_artifact_rel040`）；[asset_export_file](asset.md#asset_export_file)（REL-052，`fk_asset_export_file_rel052`）；[asset_export_record](asset.md#asset_export_record)（REL-055，`fk_asset_export_record_rel055`）；[asset_ai_label_record](asset.md#asset_ai_label_record)（REL-073，`fk_asset_ai_label_record_rel073`）；[asset_asset_reference](asset.md#asset_asset_reference)（REL-137，`fk_asset_asset_reference_rel137`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-003 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-004 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- 素材库是业务树安全边界，拥有且仅拥有一个library_root节点；不再挂brand_id。停用不物理级联删。
- active_name在未软删时为归一library_name；活动库名按租户/工作空间唯一。初始化须原子建立层级状态、首版schema和根节点。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_migration_record"></a>

## asset_migration_record — 资产复制迁移记录

**表含义**：来源/目标库、授权、版本、command和结果映射。

**逻辑定义**：DBT-032；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行365）；**字段数**：19。

**生命周期**：审计/状态留存，跨租户另审批。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`migration_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `migration_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 资产复制迁移记录主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `object_type` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 对象类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：asset, artifact | — |
| `object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 对象存储清单标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `from_library` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源库标识；资产复制迁移记录的业务字段 | 赋值：无；双侧授权后写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `to_library` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目标库标识；资产复制迁移记录的业务字段 | 赋值：无；双侧授权后写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `action` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 操作动作；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：migrate, copy | — |
| `new_object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 复制/迁移后的目标对象标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `status` | VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, running, succeeded, failed, compensating, cancelled | — |
| `source_revision` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 来源业务修订号；资产复制迁移记录的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `result_mapping` | JSON | 否 | 未声明DB默认 | 目标实体映射结果；资产复制迁移记录的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `approved_by` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 批准该高风险操作的登录账号ID，须核验权限与输入版本 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `migration_id` |
| `uk_migration_record_332ddb5` | UK | `tenant_id, migration_id` |
| `idx_migration_record_2b38a59` | IX | `tenant_id, library_id, created_at, migration_id` |
| `idx_migration_record_2693a13` | IX | `tenant_id, library_id` |
| `idx_migration_record_c9375f5` | IX | `tenant_id, from_library` |
| `idx_migration_record_02e81da` | IX | `tenant_id, to_library` |
| `uk_migration_record_edcad8c` | UK | `tenant_id, command_id` |
| `idx_migration_record_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_migration_record_rel049` / REL-049 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_migration_record_rel210` / REL-210 | `tenant_id, from_library` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_migration_record_rel211` / REL-211 | `tenant_id, to_library` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_migration_record_rel334` / REL-334 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-047 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-048 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- 普通migrate/copy只允许同tenant且两侧均授权；跨租户不复用这条UPDATE路径。command幂等，部分失败保留映射和补偿证据。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_model_access_policy"></a>

## asset_model_access_policy — 模型选用权限

**表含义**：库/工作空间的模型阶段许可与单一默认模型。

**逻辑定义**：DBT-033；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行400）；**字段数**：16。

**生命周期**：不修改AI目录能力事实，授权版本可撤销。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`policy_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `policy_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 模型选用权限主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `model_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `stage` | VARCHAR(32) | 否 | 未声明DB默认 | 解析或模型阶段编码；模型选用权限的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `enabled` | TINYINT(1) | 否 | 未声明DB默认 | 是否启用；模型选用权限的业务字段 | 赋值：无；由应用显式写入；规则：只能0或1 | IX组成列 |
| `budget_policy_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 可空逻辑引用sparkrise.account_business_policy.policy_id，policy_key必须model_budget，且catalog_scope允许本租户使用 | 赋值：NULL；规则：引用已激活不可变策略版本；NULL仅表示无额外库限额，仍受sparkrise.ai_budget_account和父run预算约束 | — |
| `policy_version` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 策略版本；模型选用权限的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受控工作空间/素材库范围键；workspace级仅在library_id为NULL时使用 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `is_default` | TINYINT(1) | 否 | 0 | 是否为本范围阶段默认模型；模型选用权限的业务字段 | 赋值：0；规则：只能0或1 | — |
| `default_stage` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 默认模型唯一性槽；模型选用权限的业务字段 | 赋值：生成列；enabled且is_default时stage，否则NULL；规则：本表规则及关联约束 | UK组成列 |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `policy_id` |
| `uk_model_access_policy_5e0f35a` | UK | `tenant_id, policy_id` |
| `idx_model_access_policy_a49591d` | IX | `tenant_id, library_id, created_at, policy_id` |
| `uk_model_access_policy_0006c8b` | UK | `tenant_id, scope_key, model_version_id, stage` |
| `idx_model_access_policy_32becfe` | IX | `tenant_id, workspace_id, library_id, enabled` |
| `idx_model_access_policy_2693a13` | IX | `tenant_id, library_id` |
| `uk_model_access_policy_ab125ce` | UK | `tenant_id, scope_key, default_stage` |
| `idx_model_access_policy_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_model_access_policy_rel149` / REL-149 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_model_access_policy_rel364` / REL-364 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-147 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-148 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-281 | `model_version_id` → [ai_model_version](ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-302 | `budget_policy_ref` → [account_business_policy](account.md#account_business_policy).`policy_id` | 0..N:1 |

### 应用规则与保留边界

- scope_key与workspace/library对应；enabled且is_default时default_stage=stage，否则NULL，UNIQUE(tenant,scope_key,default_stage)保证单一默认。
- 模型能力归ai模块的sparkrise.ai_前缀表，允许global模型也需当前库授权；旧model_registry默认/适配参数按映射分别迁权限和模型版本。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_object_manifest"></a>

## asset_object_manifest — 对象存储清单

**表含义**：上传/检疫/可用/删除状态及大小、hash、版本。

**逻辑定义**：DBT-034；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行430）；**字段数**：23。

**生命周期**：对象和DB分步提交，孤儿/删除对账。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`object_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `object_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 对象存储清单主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `bucket_alias` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受控存储桶别名；对象存储清单的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `object_key` | VARCHAR(1024) | 否 | 未声明DB默认 | 对象存储键；对象存储清单的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `key_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `size_bytes` | BIGINT UNSIGNED | 是 | NULL | 对象大小；对象存储清单的业务字段；单位byte，必须非负 | 赋值：NULL；规则：非负；业务序号/版本从1开始 | — |
| `mime` | VARCHAR(128) | 是 | NULL | 对象媒体类型；对象存储清单的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `object_version` | VARCHAR(255) | 是 | NULL | 存储后端对象版本；对象存储清单的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `purpose` | VARCHAR(32) | 否 | 未声明DB默认 | 资源使用目的；对象存储清单的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(24) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, uploaded, verified, quarantined, ready, deleting, deleted | IX组成列 |
| `owner_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务拥有模块；对象存储清单的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `owner_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 拥有该动作的业务运行标识；对象存储清单的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `attempt_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本域执行尝试标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `lease_epoch` | BIGINT UNSIGNED | 是 | NULL | 单调租约版本；对象存储清单的业务字段 | 赋值：NULL；规则：非负；业务序号/版本从1开始 | — |
| `expires_at` | DATETIME(6) | 是 | NULL | 过期时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `sha256` | BINARY(32) | 是 | NULL | 原始内容SHA256指纹；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `object_etag` | VARCHAR(255) | 是 | NULL | 存储后端ETag；对象存储清单的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `object_id` |
| `uk_object_manifest_a084be3` | UK | `tenant_id, object_id` |
| `idx_object_manifest_c40d6a3` | IX | `tenant_id, library_id, created_at, object_id` |
| `uk_object_manifest_62442a6` | UK | `bucket_alias, key_hash` |
| `idx_object_manifest_33cb5e0` | IX | `tenant_id, status, created_at` |
| `idx_object_manifest_d5e123d` | IX | `status, expires_at` |
| `idx_object_manifest_2693a13` | IX | `tenant_id, library_id` |
| `idx_object_manifest_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_object_manifest_rel140` / REL-140 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_object_manifest_rel361` / REL-361 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[asset_avatar](asset.md#asset_avatar)（REL-200，`fk_asset_avatar_rel200`）；[asset_knowledge](asset.md#asset_knowledge)（REL-198，`fk_asset_knowledge_rel198`）；[asset_knowledge](asset.md#asset_knowledge)（REL-199，`fk_asset_knowledge_rel199`）；[asset_asset_license](asset.md#asset_asset_license)（REL-205，`fk_asset_asset_license_rel205`）；[asset_asset_version](asset.md#asset_asset_version)（REL-192，`fk_asset_asset_version_rel192`）；[asset_artifact](asset.md#asset_artifact)（REL-201，`fk_asset_artifact_rel201`）；[asset_artifact](asset.md#asset_artifact)（REL-202，`fk_asset_artifact_rel202`）；[asset_export_file](asset.md#asset_export_file)（REL-203，`fk_asset_export_file_rel203`）；[asset_ai_label_record](asset.md#asset_ai_label_record)（REL-204，`fk_asset_ai_label_record_rel204`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-138 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-139 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- bucket_alias/object_key由受控服务分配且隔离tenant；key_hash冲突时核对原key并拒绝覆盖。ready需大小/MIME/hash/检疫和许可校验通过。
- 对象上传/DB提交不是同一个事务；pending/临时对象可过期回收，已登记对象按引用与保留期清理。ETag不冒充sha256。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_outbox_event"></a>

## asset_outbox_event — 可靠发件箱（asset 实例）

**表含义**：业务同事务记录工作派发或跨模块事件，分别交Celery Redis Broker（内层签名V3）或本地目标Inbox处理器。

**逻辑定义**：DBT-071；**所属模块**：asset；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行917）；**字段数**：24。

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
| `idx_asset_outbox_event_6105863` | IX | `tenant_id, library_id, created_at, event_id` |
| `uk_asset_outbox_event_b76c6d7` | UK | `scope_key, aggregate_type, aggregate_id, aggregate_revision, event_type` |
| `idx_asset_outbox_event_566d541` | IX | `status, available_at, event_id` |
| `idx_asset_outbox_event_d9a78ec` | IX | `status, lease_until` |
| `idx_asset_outbox_event_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="asset_parse_task"></a>

## asset_parse_task — 素材解析业务任务

**表含义**：解析参数与workflow_run受控查询状态投影。

**逻辑定义**：DBT-035；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行607）；**字段数**：22。

**生命周期**：run单写；旧状态非第二真值。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`parse_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `parse_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材解析业务任务主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `asset_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'parsing' | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：'parsing'；规则：允许值：parsing, success, failed | — |
| `stage` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'queued' | 解析或模型阶段编码；具体允许值见本行枚举规则 | 赋值：'queued'；规则：允许值：queued, probing, chunking, transcribing, tagging, embedding, compliance, indexing, done, failed | — |
| `progress` | BIGINT | 否 | 0 | 进度百分比投影；素材解析业务任务的业务字段 | 赋值：0；规则：0～100；只能从真实阶段状态计算，不伪造时间线性进度 | — |
| `retry_count` | BIGINT | 否 | 0 | 历史重试次数；素材解析业务任务的业务字段 | 赋值：0；规则：本表规则及关联约束 | — |
| `error_code` | VARCHAR(512) | 是 | '' | 标准错误码；素材解析业务任务的业务字段 | 赋值：''；规则：本表规则及关联约束 | — |
| `retryable` | TINYINT(1) | 否 | 1 | 是否允许重试；素材解析业务任务的业务字段 | 赋值：1；规则：只能0或1 | — |
| `degrade` | JSON | 否 | 未声明DB默认 | 各解析阶段的降级原因/状态映射；字段设计为JSON对象，不是BOOL，也不等于asset.degraded总标志 | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `workflow_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `last_run_version` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 已同步的运行状态版本；素材解析业务任务的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `index_status` | VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 检索可用状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：pending, indexing, searchable, degraded, failed, revoked | — |
| `asset_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本次解析固定的素材版本标识；必须属于同租户同asset_id | 赋值：无；由应用显式写入；规则：不可随asset.current_version_id后续变化；与run输入hash一致 | IX组成列；FK组成列 |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |
| `points_reservation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 点数预约标识；来源/约束见本表关系项 | 赋值：NULL；规则：可空：缺价期/无预约受理的历史任务为NULL；AS-16受理事务与点数预约同写，仅作收尾结算/释放凭据 | — |
| `points_reserved` | BIGINT | 是 | NULL | 本次解析冻结的点数（BUG-10 有价才受理） | 赋值：NULL；规则：可空：与points_reservation_id同写；收尾时非空且>0才按成功结算（actual=reserved）/失败释放，预约TTL兜底 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `parse_id` |
| `uk_parse_task_e8e2b6a` | UK | `tenant_id, parse_id` |
| `idx_parse_task_b699599` | IX | `tenant_id, library_id, created_at, parse_id` |
| `idx_parse_task_2693a13` | IX | `tenant_id, library_id` |
| `idx_parse_task_07b259e` | IX | `tenant_id, library_id, asset_id` |
| `idx_parse_task_9acb10f` | IX | `tenant_id, workflow_run_id` |
| `idx_parse_task_3d3d66c` | IX | `tenant_id, asset_id, created_at` |
| `idx_parse_task_version` | IX | `tenant_id, asset_id, asset_version_id` |
| `idx_parse_task_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_parse_task_rel283` / REL-283 | `tenant_id, workflow_run_id` → [asset_workflow_run](asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_asset_parse_task_rel025` / REL-025 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_parse_task_rel193` / REL-193 | `tenant_id, library_id, asset_id` → [asset_asset](asset.md#asset_asset).`tenant_id, library_id, asset_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_parse_task_rel301` / REL-301 | `tenant_id, asset_id, asset_version_id` → [asset_asset_version](asset.md#asset_asset_version).`tenant_id, asset_id, version_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_asset_parse_task_rel326` / REL-326 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-023 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-024 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |

### 应用规则与保留边界

- workflow_run为执行权威，status/stage/progress只是受控查询投影，按last_run_version同域提交。
- degrade保留旧阶段JSON对象；asset.degraded才是总体BOOL标记，不能把两者强转为同类型。
- asset_version_id固定解析输入，关联同asset_id的asset_version；重新上传新版本创建新业务任务，不能覆盖旧run输入。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- points_reservation_id/points_reserved 记录AS-16受理时同事务冻结的点数预约（与account_points_reservation同租户；缺价期/无预约的历史任务为NULL，不猜金额）；解析收尾CAS成功后按成功结算（actual=reserved）/失败释放，二者为空或points_reserved≤0时不结算，预约TTL兜底。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_product_profile"></a>

## asset_product_profile — 产品节点业务资料

**表含义**：product语义节点的卖点/价格/展示输入，不随层级数量变化。

**逻辑定义**：DBT-083；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行540）；**字段数**：15。

**生命周期**：库内管理，停用保护引用/历史。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`node_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可信租户标识；不是公司节点 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库；树不能跨库挂接 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | product节点ID，与business_node一对一 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK；IX组成列；FK组成列 |
| `product_code` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 可选内部产品编码；允许不同公司/品牌重复，用于检索，不代替稳定node_id | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `description` | LONGTEXT | 是 | 未声明DB默认 | 产品说明 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `selling_points` | JSON | 否 | 未声明DB默认 | 受控卖点数组；不得作为已验证事实自动对外宣称 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `product_views` | JSON | 否 | 未声明DB默认 | 展示角度/对象引用，按许可验证；从原brand字段移入 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `price_amount` | DECIMAL(18,6) | 是 | NULL | 展示价格；不作为客户点数/供应商成本 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `currency` | CHAR(3) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 价格币种；与price_amount同时为空或非空 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `scenes` | JSON | 否 | 未声明DB默认 | 适用场景列表 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `claims_evidence` | JSON | 否 | 未声明DB默认 | 功效/卖点证据引用与审核状态，私有对象鉴权 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC更新时间；不可变记录保持创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 本行乐观锁版本；与库tree_revision不同 | 赋值：1；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `node_id` |
| `idx_product_profile_2693a13` | IX | `tenant_id, library_id` |
| `idx_product_profile_382ba0b` | IX | `tenant_id, library_id, node_id` |
| `idx_product_profile_code` | IX | `tenant_id, library_id, product_code, node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_product_profile_rel309` / REL-309 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_product_profile_rel319` / REL-319 | `tenant_id, library_id, node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- profile_kind必须product；公司/品牌从受控路径上下文解析，编码可跨公司重复，选择和授权均使用稳定node_id。
- 核心资料在本表，扩展字段在business_node.attributes；禁止在两处放同名可写字段。
- 输入固定node/profile/schema/tree版本和摘要；重命名/移动不改写历史生成/账单。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_stage_cache"></a>

## asset_stage_cache — 摄入阶段缓存

**表含义**：按素材版本/阶段/输入hash/模型版本复用结果。

**逻辑定义**：DBT-036；**所属模块**：asset；**初始化批次**：[ddl-DB-02.sql](../ddl-DB-02.sql)（建表说明起始行762）；**字段数**：18。

**生命周期**：可重算，删前保留实际付费副作用记录。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`cache_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | — |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library | 赋值：无；可信上下文显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `asset_uid` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `stage` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 解析或模型阶段编码；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：probe, chunk, transcribe, tag, embed, compliance, index | UK组成列 |
| `stage_version` | VARCHAR(512) | 否 | 未声明DB默认 | 阶段实现版本；摄入阶段缓存的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `output_json` | JSON | 否 | 未声明DB默认 | 阶段结构化结果；摄入阶段缓存的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `cache_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 摄入阶段缓存主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `asset_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 素材版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `input_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范输入SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `output_ref` | VARCHAR(1024) | 是 | NULL | 结果对象或受控记录引用；摄入阶段缓存的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `model_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `prompt_version_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 提示词版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：building, succeeded, failed | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：无；由应用显式写入；规则：library非空则node必须非空且同库；无库的合法平台/工作空间分支两者均NULL；子记录从权威父对象继承，不能独立改归属 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `cache_id` |
| `uk_stage_cache_39ea88d` | UK | `tenant_id, cache_id` |
| `idx_stage_cache_c8f132a` | IX | `tenant_id, library_id, created_at, cache_id` |
| `idx_stage_cache_2693a13` | IX | `tenant_id, library_id` |
| `idx_stage_cache_5574946` | IX | `tenant_id, asset_uid, asset_version_id` |
| `uk_stage_cache_a8d851c` | UK | `tenant_id, asset_version_id, stage, stage_version, input_hash` |
| `idx_stage_cache_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_stage_cache_rel028` / REL-028 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_stage_cache_rel327` / REL-327 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：建表内 |
| `fk_asset_stage_cache_rel194` / REL-194 | `tenant_id, asset_uid, asset_version_id` → [asset_asset_version](asset.md#asset_asset_version).`tenant_id, asset_id, version_id` | [ddl-DB-02.sql](../ddl-DB-02.sql)：批内延迟ALTER |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-026 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | N:1 |
| REL-027 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-261 | `model_version_id` → [ai_model_version](ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-262 | `prompt_version_id` → [ai_prompt_version](ai.md#ai_prompt_version).`prompt_version_id` | N:1 |

### 应用规则与保留边界

- U(tenant,asset_version,stage,stage_version,input_hash)；input_hash必须含实际模型/prompt/参数和许可相关版本，避免切模型误复用。
- 同一输入不同结果hash属于异常；结果大文本只存output_ref，output_json保结构化小结果并受schema约束。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="asset_workflow_approval"></a>

## asset_workflow_approval — 人工审批（asset 实例）

**表含义**：输入hash/修订绑定的高风险动作批准。

**逻辑定义**：DBT-072；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行643）；**字段数**：18。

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
| `uk_asset_workflow_approval_812c2a9` | UK | `tenant_id, approval_id` |
| `idx_asset_workflow_approval_fa5b92f` | IX | `tenant_id, library_id, created_at, approval_id` |
| `uk_asset_workflow_approval_3f52381` | UK | `tenant_id, run_id, action_key, input_hash` |
| `idx_asset_workflow_approval_16ca453` | IX | `tenant_id, status, expires_at` |
| `idx_asset_workflow_approval_f1bad79` | IX | `tenant_id, run_id` |
| `idx_asset_workflow_approval_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_workflow_approval_rel298` / REL-298 | `tenant_id, run_id` → [asset_workflow_run](asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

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


<a id="asset_workflow_attempt"></a>

## asset_workflow_attempt — 执行尝试（asset 实例）

**表含义**：每次Worker领取/心跳/终结与epoch证据。

**逻辑定义**：DBT-073；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行673）；**字段数**：20。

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
| `uk_asset_workflow_attempt_7195c3c` | UK | `tenant_id, attempt_id` |
| `idx_asset_workflow_attempt_b4c0e0f` | IX | `tenant_id, library_id, created_at, attempt_id` |
| `uk_asset_workflow_attempt_e1a4f60` | UK | `tenant_id, run_id, attempt_no` |
| `uk_asset_workflow_attempt_84157cb` | UK | `tenant_id, run_id, lease_epoch` |
| `idx_asset_workflow_attempt_f16af33` | IX | `status, heartbeat_at` |
| `idx_asset_workflow_attempt_f1bad79` | IX | `tenant_id, run_id` |
| `idx_asset_workflow_attempt_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_workflow_attempt_rel296` / REL-296 | `tenant_id, run_id` → [asset_workflow_run](asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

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


<a id="asset_workflow_event"></a>

## asset_workflow_event — 运行事件（asset 实例）

**表含义**：单run递增序列的不可变事件，用于SSE恢复。

**逻辑定义**：DBT-074；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行706）；**字段数**：17。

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
| `uk_asset_workflow_event_e60d2ad` | UK | `tenant_id, event_id` |
| `idx_asset_workflow_event_6105863` | IX | `tenant_id, library_id, created_at, event_id` |
| `uk_asset_workflow_event_65b006d` | UK | `tenant_id, run_id, seq` |
| `idx_asset_workflow_event_65b006d` | IX | `tenant_id, run_id, seq` |
| `idx_asset_workflow_event_7f8671b` | IX | `created_at, event_id` |
| `idx_asset_workflow_event_f1bad79` | IX | `tenant_id, run_id` |
| `idx_asset_workflow_event_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_workflow_event_rel297` / REL-297 | `tenant_id, run_id` → [asset_workflow_run](asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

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


<a id="asset_workflow_run"></a>

## asset_workflow_run — 业务工作流运行（asset 实例）

**表含义**：本域任务的状态/租约/输入版本与SSE重放根。

**逻辑定义**：DBT-075；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行459）；**字段数**：40。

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
| `uk_asset_workflow_run_f1bad79` | UK | `tenant_id, run_id` |
| `idx_asset_workflow_run_5ebea39` | IX | `tenant_id, library_id, created_at, run_id` |
| `uk_asset_workflow_run_edcad8c` | UK | `tenant_id, command_id` |
| `idx_asset_workflow_run_a174557` | IX | `status, next_attempt_at, priority, run_id` |
| `idx_asset_workflow_run_d9a78ec` | IX | `status, lease_until` |
| `idx_asset_workflow_run_922354d` | IX | `tenant_id, library_id, business_node_id` |
| `idx_asset_workflow_run_8bf142b` | IX | `tenant_id, private_account_id, conversation_id` |
| `uk_asset_workflow_run_a64ba88` | UK | `tenant_id, private_account_id, conversation_id, run_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[asset_audit_record](asset.md#asset_audit_record)（REL-299，`fk_asset_audit_record_rel299`）；[asset_export_file](asset.md#asset_export_file)（REL-285，`fk_asset_export_file_rel285`）；[asset_parse_task](asset.md#asset_parse_task)（REL-283，`fk_asset_parse_task_rel283`）；[asset_workflow_approval](asset.md#asset_workflow_approval)（REL-298，`fk_asset_workflow_approval_rel298`）；[asset_workflow_attempt](asset.md#asset_workflow_attempt)（REL-296，`fk_asset_workflow_attempt_rel296`）；[asset_workflow_event](asset.md#asset_workflow_event)（REL-297，`fk_asset_workflow_event_rel297`）；[asset_workflow_step](asset.md#asset_workflow_step)（REL-295，`fk_asset_workflow_step_rel295`）；[asset_knowledge](asset.md#asset_knowledge)（REL-284，`fk_asset_knowledge_rel284`）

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


<a id="asset_workflow_step"></a>

## asset_workflow_step — 已提交阶段（asset 实例）

**表含义**：步骤精确调用输入快照/hash/版本、结果和供应商调用引用。

**逻辑定义**：DBT-076；**所属模块**：asset；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行736）；**字段数**：19。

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
| `uk_asset_workflow_step_998f380` | UK | `tenant_id, step_id` |
| `idx_asset_workflow_step_c594c77` | IX | `tenant_id, library_id, created_at, step_id` |
| `uk_asset_workflow_step_69abdda` | UK | `tenant_id, run_id, step_key, step_version, input_hash` |
| `idx_asset_workflow_step_7edf43c` | IX | `run_id, status` |
| `idx_asset_workflow_step_f1bad79` | IX | `tenant_id, run_id` |
| `idx_asset_workflow_step_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_asset_workflow_step_rel295` / REL-295 | `tenant_id, run_id` → [asset_workflow_run](asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |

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
