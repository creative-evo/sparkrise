# account模块数据库字典

日期：2026-12-15。用途：账号、租户、权限、点数与现金。本模块25张激活表，408列。返回[数据库入口](../README.md)；[完整关系说明](../RELATIONSHIPS.md)。

本文件是冻结DDL的阅读投影；类型/NULL/默认/键来自SQL，业务规则来自字段设计源，应用规则不冒充数据库CHECK。无真实数据库连接或生产验收。字段中的JS编号与通用规则见[字段约定](../FIELD-CONVENTIONS.md)。

## 表目录

- [account_account：登录账号](#account_account)
- [account_admin_operation：平台受控操作申请与回执](#account_admin_operation)
- [account_alert_record：本域告警状态（account 实例）](#account_alert_record)
- [account_billing_record：不可变点数账单](#account_billing_record)
- [account_business_policy：计费业务策略版本](#account_business_policy)
- [account_cash_entry：不可变收款与退款资金分录](#account_cash_entry)
- [account_configuration_binding：受控配置生效绑定及版本守卫（account 实例）](#account_configuration_binding)
- [account_configuration_version：受控配置文档版本（account 实例）](#account_configuration_version)
- [account_customer_invitation：客户团队一次性邀请](#account_customer_invitation)
- [account_dead_letter：本域死信（account 实例）](#account_dead_letter)
- [account_idempotency_record：命令幂等记录（account 实例）](#account_idempotency_record)
- [account_inbox_receipt：消费去重回执（account 实例）](#account_inbox_receipt)
- [account_membership：租户成员](#account_membership)
- [account_membership_scope：成员资源授权](#account_membership_scope)
- [account_notification：用户通知](#account_notification)
- [account_outbox_event：可靠发件箱（account 实例）](#account_outbox_event)
- [account_platform_operator：平台工作人员身份](#account_platform_operator)
- [account_points_account：客户点数账户](#account_points_account)
- [account_points_reservation：点数预约](#account_points_reservation)
- [account_recharge_order：现金购买点数订单](#account_recharge_order)
- [account_role_capability：租户角色能力](#account_role_capability)
- [account_security_audit：安全操作审计](#account_security_audit)
- [account_tenant：租户](#account_tenant)
- [account_token_revocation：令牌吊销](#account_token_revocation)
- [account_workspace：工作空间](#account_workspace)

<a id="account_account"></a>

## account_account — 登录账号

**表含义**：全局登录身份与口令哈希；租户角色由membership授予。

**逻辑定义**：DBT-001；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行18）；**字段数**：10。

**生命周期**：账号停用不删除账本/审计。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`account_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 登录账号主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK |
| `account_name` | VARCHAR(191) | 否 | 未声明DB默认 | 登录名；登录账号的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `password_hash` | VARCHAR(255) | 否 | 未声明DB默认 | 经批准的成熟口令KDF编码串，包含算法、盐和参数（例如PHC格式）；不是单次SHA256。旧哈希升级需独立迁移/登录兼容计划 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'enabled' | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：'enabled'；规则：允许值：enabled, disabled | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `display_name` | VARCHAR(255) | 是 | NULL | 显示名称；登录账号的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `password_changed_at` | DATETIME(6) | 是 | NULL | 口令最后修改时间；登录账号的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `credential_version` | BIGINT UNSIGNED | 否 | 1 | 口令更改/全局停用时递增，客户会话核验使旧会话失效 | 赋值：1；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `account_id` |
| `uk_account_414d405` | UK | `account_name` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[account_platform_operator](account.md#account_platform_operator)（REL-372，`fk_account_platform_operator_rel372`）；[account_membership](account.md#account_membership)（REL-176，`fk_account_membership_rel176`）；[account_customer_invitation](account.md#account_customer_invitation)（REL-377，`fk_account_customer_invitation_rel377`）；[account_customer_invitation](account.md#account_customer_invitation)（REL-378，`fk_account_customer_invitation_rel378`）；[account_customer_invitation](account.md#account_customer_invitation)（REL-379，`fk_account_customer_invitation_rel379`）；[account_token_revocation](account.md#account_token_revocation)（REL-178，`fk_account_token_revocation_rel178`）；[account_notification](account.md#account_notification)（REL-179，`fk_account_notification_rel179`）；[account_recharge_order](account.md#account_recharge_order)（REL-418，`fk_account_recharge_order_rel418`）；[account_billing_record](account.md#account_billing_record)（REL-180，`fk_account_billing_record_rel180`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- account_name按产品登录规则归一，唯一大小写语义明确；密码哈希由成熟KDF库生成/验证，哈希迁移另批准。
- 删除登录账号先脱敏/停用，不能级联删账单或安全证据；账号与外部平台external_account_id完全不同。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_admin_operation"></a>

## account_admin_operation — 平台受控操作申请与回执

**表含义**：高风险审批、最小跨域命令、幂等回执和审计。

**逻辑定义**：DBT-085；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行278）；**字段数**：23。

**生命周期**：停用与审计保留，禁止随成员删除级联清理。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`operation_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `operation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 平台操作稳定ID | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK；IX组成列 |
| `action_key` | VARCHAR(96) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 代码注册的管理动作，确定owner/权限/审批要求 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `target_tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 目标租户；平台级/创建前可空，按action验证 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列 |
| `target_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 动作目录派生的拥有域，不接受任意路由 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `target_resource_type` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受控目标类型 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `target_resource_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 已有或预生成目标资源ID；依动作核验 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `requester_operator_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 发起工作人员 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `approver_operator_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 独立审批人；无需双人审批的低风险动作可空 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `approval_required` | BOOL | 否 | 1 | 由服务端动作目录派生；客户端不能选择 | 赋值：1；规则：本表规则及关联约束 | — |
| `request_body` | JSON | 否 | 未声明DB默认 | JS-19：白名单动作参数/安全原因与证据引用，不含Key或密码 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `request_hash` | BINARY(32) | 否 | 未声明DB默认 | 动作/目标/参数规范化SHA256，审批后不得改 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `idempotency_key` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 安全不透明幂等键，不含个人信息 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 发给拥有域的稳定命令ID；重试/查单沿用 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `status` | VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 操作状态 | 赋值：无；由应用显式写入；规则：允许值：pending_approval, approved, executing, succeeded, failed, rejected, expired, unknown | IX组成列 |
| `authentication_context` | JSON | 否 | 未声明DB默认 | JS-19：双方issuer/acr/amr/auth_time与权限版本摘要；非完整token | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `expires_at` | DATETIME(6) | 否 | 未声明DB默认 | 批准/执行截止；执行后unknown不按到期当失败 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `approved_at` | DATETIME(6) | 是 | NULL | 高风险批准时间；低风险自动进入approved时可空 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `executed_at` | DATETIME(6) | 是 | NULL | 确认完成时间 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `result_summary` | JSON | 是 | 未声明DB默认 | 脱敏结果/目标命令引用；不得包含客户原文或Secret | 赋值：NULL；规则：本表规则及关联约束 | — |
| `error_code` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 明确错误或待对账原因 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC更新时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 本行乐观锁版本 | 赋值：1；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `operation_id` |
| `idx_admin_operation_4e77684` | IX | `requester_operator_id` |
| `idx_admin_operation_a80ff74` | IX | `approver_operator_id` |
| `uk_admin_operation_198dc0c` | UK | `requester_operator_id, idempotency_key` |
| `uk_admin_operation_5bfa4e1` | UK | `command_id` |
| `idx_admin_operation_6c3ab2d` | IX | `target_tenant_id, created_at, operation_id` |
| `idx_admin_operation_d5e123d` | IX | `status, expires_at` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_admin_operation_rel373` / REL-373 | `requester_operator_id` → [account_platform_operator](account.md#account_platform_operator).`operator_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_admin_operation_rel374` / REL-374 | `approver_operator_id` → [account_platform_operator](account.md#account_platform_operator).`operator_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[account_recharge_order](account.md#account_recharge_order)（REL-424，`fk_account_recharge_order_rel424`）；[account_cash_entry](account.md#account_cash_entry)（REL-426，`fk_account_cash_entry_rel426`）；[account_billing_record](account.md#account_billing_record)（REL-382，`fk_account_billing_record_rel382`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-375 | `target_tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | 0..N:1 |

### 应用规则与保留边界

- 高风险点数增补/更正、平台岗位授予、全局定价/权益激活必须双方不同且有权；不可配置关闭MFA/审计/双人检查。
- 执行前再次验证参数hash/目标/双方状态和新鲜认证；同action的权限不能凭客户JWT/内网位置推断。
- 低风险动作approval_required=false且approver=NULL，发起人通过授权/新鲜认证后可直接approved；是否低风险由受审代码目录决定。
- 状态pending_approval→approved/rejected/expired；approved→executing/expired；executing→succeeded/failed/unknown；unknown只查原command，不按TTL重新执行。
- 跨域结果未知先对账；account本域点数账本与此操作成功/audit/Outbox同UoW，审批和账本不可删除覆盖。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_alert_record"></a>

## account_alert_record — 本域告警状态（account 实例）

**表含义**：告警去重、送达/恢复与次数，非业务成功真值。

**逻辑定义**：DBT-066；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行34）；**字段数**：24。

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
| `idx_account_alert_record_8b7ca94` | IX | `tenant_id, library_id, created_at, alert_id` |
| `uk_account_alert_record_396d228` | UK | `scope_key, dedup_key` |
| `idx_account_alert_record_eb06752` | IX | `status, delivery_status, last_seen_at` |
| `idx_account_alert_record_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="account_billing_record"></a>

## account_billing_record — 不可变点数账单

**表含义**：充值、扣点与退款事件，引用预约/原单和命令。

**逻辑定义**：DBT-002；**所属模块**：account；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行44）；**字段数**：25。

**生命周期**：仅追加，错误以补偿账单修正。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`bill_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `bill_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 不可变点数账单主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：业务run收费有库则二者同库且非空；租户/工作空间级grant/adjustment两者NULL，不伪造产品归属 | IX组成列 |
| `owner_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 拥有该动作的业务运行标识；不可变点数账单的业务字段 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `change_points` | BIGINT | 否 | 未声明DB默认 | 点数变动额；不可变点数账单的业务字段；单位整数点，不与货币直接相加 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `balance_after` | BIGINT | 否 | 未声明DB默认 | 变动后点数总额；不可变点数账单的业务字段；单位整数点，不与货币直接相加 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `idempotency_key` | VARCHAR(1024) | 否 | 未声明DB默认 | 查询接口兼容幂等键，服务端验证为非敏感不透明值；不得使用访问token | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `points_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 点数账户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `reservation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 点数预约标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `origin_bill_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 原账单标识；refund指原charge，purchase_refund指原recharge，其他分支按规则为空 | 赋值：NULL；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `operation` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 操作类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：charge, refund, recharge, grant, adjustment, purchase_refund | — |
| `pricing_policy_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 冻结定价策略版本标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `request_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `owner_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务拥有模块；不可变点数账单的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `refund_kind` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 退款类型；具体允许值见本行枚举规则 | 赋值：NULL；规则：允许值：full | UK组成列 |
| `actor_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 操作登录账号标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：业务run收费有库则二者同库且非空；租户/工作空间级grant/adjustment两者NULL，不伪造产品归属 | IX组成列 |
| `scope_snapshot` | JSON | 否 | 未声明DB默认 | JS-17：接受时固定node/祖先ID路径、语义profile版本/hash、schema版本、tree/authz版本和来源；不被当前树改写 | 赋值：无；由应用显式写入；规则：有库收费保存JS-17完整节点快照；无库增补/更正保存tenant/workspace范围的结构化快照，不用NULL或虚构节点 | — |
| `admin_operation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 平台点数增补/更正的唯一操作ID；普通业务扣退可空 | 赋值：NULL；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `actor_operator_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 人工平台点数操作发起人；与客户actor_account_id分开 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `bill_id` |
| `uk_billing_record_c83d38a` | UK | `tenant_id, bill_id` |
| `idx_billing_record_5b336a3` | IX | `tenant_id, library_id, created_at, bill_id` |
| `idx_billing_record_da8c6ef` | IX | `tenant_id` |
| `idx_billing_record_1f110c1` | IX | `tenant_id, workspace_id` |
| `idx_billing_record_6d0b497` | IX | `actor_account_id` |
| `idx_billing_record_f4dde40` | IX | `tenant_id, points_account_id` |
| `idx_billing_record_8b4704d` | IX | `tenant_id, reservation_id` |
| `idx_billing_record_7e90a84` | IX | `tenant_id, origin_bill_id` |
| `idx_billing_record_78105eb` | IX | `pricing_policy_id` |
| `uk_billing_record_edcad8c` | UK | `tenant_id, command_id` |
| `uk_billing_record_34e4ff4` | UK | `tenant_id, origin_bill_id, refund_kind` |
| `idx_billing_record_98f766b` | IX | `tenant_id, points_account_id, created_at, bill_id` |
| `idx_billing_record_922354d` | IX | `tenant_id, library_id, business_node_id` |
| `idx_billing_record_30b3bd7` | IX | `admin_operation_id` |
| `idx_billing_record_7d083b2` | IX | `actor_operator_id` |
| `uk_billing_record_30b3bd7` | UK | `admin_operation_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_billing_record_rel183` / REL-183 | `tenant_id, reservation_id` → [account_points_reservation](account.md#account_points_reservation).`tenant_id, reservation_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_account_billing_record_rel184` / REL-184 | `tenant_id, origin_bill_id` → [account_billing_record](account.md#account_billing_record).`tenant_id, bill_id` | [ddl-DB-03.sql](../ddl-DB-03.sql)：建表内 |
| `fk_account_billing_record_rel008` / REL-008 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_account_billing_record_rel009` / REL-009 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_account_billing_record_rel180` / REL-180 | `actor_account_id` → [account_account](account.md#account_account).`account_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_account_billing_record_rel182` / REL-182 | `tenant_id, points_account_id` → [account_points_account](account.md#account_points_account).`tenant_id, points_account_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_account_billing_record_rel185` / REL-185 | `pricing_policy_id` → [account_business_policy](account.md#account_business_policy).`policy_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_account_billing_record_rel382` / REL-382 | `admin_operation_id` → [account_admin_operation](account.md#account_admin_operation).`operation_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_account_billing_record_rel383` / REL-383 | `actor_operator_id` → [account_platform_operator](account.md#account_platform_operator).`operator_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[account_billing_record](account.md#account_billing_record)（REL-184，`fk_account_billing_record_rel184`）；[account_cash_entry](account.md#account_cash_entry)（REL-430，`fk_account_cash_entry_rel430`）

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-010 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-321 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- purchase_refund为现金订单全额退款回收点数，change_points=-原recharge.change_points、origin_bill_id指原recharge、refund_kind=full；原refund仍为返还失败扣点的正变动，不能混用。purchase_refund与cash_entry.refund、冻结结算同account UoW提交。

- 账单追加不可变：charge<0，refund/recharge/grant>0，adjustment非零且不得使total<reserved；refund的origin_bill_id/refund_kind=full同时非空，其他操作二者NULL。
- 本版退款仅full：退款额必须等于原charge绝对值，原单限同一账户/租户，UNIQUE(tenant_id,origin_bill_id,refund_kind)只允许一次；不接受客户端任意退款金额，不用adjustment冒称部分退款。以后部分退款需新增显式合同/约束/迁移。
- balance_after为总点数快照，不是扣除预约后的可用余额；敏感操作含actor和审计。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- grant/adjustment必须有admin_operation_id/actor_operator_id、授权/双人审批及原因证据；recharge用于25§21当前线下公司核款/资金分录，首期无在线支付网关。
- 业务charge/refund保持节点快照；租户/工作空间总账户的人工点数无library/node，不能为满足非空条件而挂第一产品。
- charge/refund必须保留合法library/node及原运行范围；grant/adjustment可按目标账户使用无库快照。账单公共DTO不暴露operator OIDC标识/审批安全细节，仅显示安全来源/原因摘要。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_business_policy"></a>

## account_business_policy — 计费业务策略版本

**表含义**：受控global/tenant点数定价等白名单策略，默认纯AI10点/混剪12点。

**逻辑定义**：DBT-003；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行67）；**字段数**：14。

**生命周期**：版本不可变，激活指针单一，旧run绑定旧版。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`policy_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `policy_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 计费业务策略版本主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK |
| `catalog_scope` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目录作用域global或tenant，平台目录只有平台服务身份可写 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `owner_tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 租户私有目录的所有者；global必须NULL，tenant必须非空 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `scope_key` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目录归一范围键platform或tenant:<id>；与catalog_scope/owner_tenant_id一致，避免NULL唯一键漏洞 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `policy_key` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受控业务策略键；计费业务策略版本的业务字段 | 赋值：无；由应用显式写入；规则：允许值：pricing, model_budget, feature_access | UK组成列 |
| `version_no` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 业务版本序号；计费业务策略版本的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | UK组成列 |
| `schema_version` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 协议schema版本；计费业务策略版本的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `policy_body` | JSON | 否 | 未声明DB默认 | 策略JSON内容；计费业务策略版本的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：draft, active, retired | — |
| `active_key` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 活动策略唯一性槽；计费业务策略版本的业务字段 | 赋值：生成列；active时policy_key，否则NULL；规则：本表规则及关联约束 | UK组成列 |
| `activated_at` | DATETIME(6) | 是 | NULL | 版本激活时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `policy_id` |
| `uk_business_policy_59e954b` | UK | `scope_key, policy_key, version_no` |
| `uk_business_policy_1dccec2` | UK | `scope_key, active_key` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[account_recharge_order](account.md#account_recharge_order)（REL-419，`fk_account_recharge_order_rel419`）；[account_billing_record](account.md#account_billing_record)（REL-185，`fk_account_billing_record_rel185`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- pricing策略policy_body包含pure_ai_points=10/mix_cut_points=12及schema版本；客户点数不是订阅或现金费用。只有受控白名单策略可落库，Secret不在policy_body。
- active_key仅status=active时为policy_key；UNIQUE(scope_key,active_key)允许多个草稿/历史但只允许一条活动策略。
- 激活新定价同域事务撤旧/启新，已有run/预约/账单固定原pricing_policy_id和cost_points，不随当前价漂移。
- model_budget策略只施加额外库/工作空间上限，含currency、window_seconds、max_cost、max_tokens和max_concurrency；不得提升全局budget_account或父run上限；调用接受时固定策略版本。
- feature_access是租户/全局默认的功能/单位配额/有效期策略（JS-18），不是角色/订阅；新付费动作缺有效策略拒绝。Nacos仅暂停/限流，不保存第二商业策略真值。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_cash_entry"></a>

## account_cash_entry — 不可变收款与退款资金分录

**表含义**：不可变收款与退款资金分录；首期线下公司转账/财务双人核验，非在线支付网关。

**逻辑定义**：DBT-093；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行2215）；**字段数**：21。

**生命周期**：资金和点数回执/对账按受审财务保留，不按普通HTTP幂等TTL删除。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`entry_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `entry_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 现金资金分录稳定ID；只追加 | 赋值：应用生成；规则：PK | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 由原订单继承租户，不信客户端 | 赋值：可信订单；规则：FK | UK组成列；IX组成列；FK组成列 |
| `order_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 对应原充值订单，差异款亦须明确挂单 | 赋值：应用显式；规则：FK | UK组成列；IX组成列；FK组成列 |
| `kind` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 已确认银行资金事实类型 | 赋值：应用显式；规则：receipt/refund/unmatched_receipt/unmatched_refund | — |
| `amount` | DECIMAL(20,6) | 否 | 未声明DB默认 | 凭证实际现金金额，正数；方向由kind决定 | 赋值：应用显式；规则：>0且首期CNY小数<=2位 | — |
| `currency` | CHAR(3) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'CNY' | 原真实交易币种，首期仅CNY | 赋值：'CNY'；规则：禁止汇兑 | — |
| `merchant_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 受审公司收款账户引用，不是登录凭据 | 赋值：冻结收款主体；规则：与原订单/凭证相符 | UK组成列 |
| `external_transaction_id` | VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 稳定银行交易流水号；禁止用文件行号/attempt代替 | 赋值：真实银行凭证；规则：U merchant/transaction | UK组成列 |
| `evidence_ref` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 财务受权档案稳定证明ID，无任意URL | 赋值：受审归档ID；规则：只财务/审计可验证 | — |
| `evidence_hash` | BINARY(32) | 否 | 未声明DB默认 | 核款/退款凭证内容指纹，不能用hash代替人工真实性核验 | 赋值：应用显式；规则：不可变 | — |
| `occurred_at` | DATETIME(6) | 否 | 未声明DB默认 | 银行资金真实发生时间 | 赋值：凭证UTC；规则：原时区规范转换 | — |
| `confirmed_at` | DATETIME(6) | 否 | 未声明DB默认 | 双人核验并提交确认的时间 | 赋值：应用UTC；规则：不可变 | — |
| `admin_operation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 执行本分录的批准管理操作 | 赋值：受审操作；规则：FK/U | UK组成列；FK组成列 |
| `actor_operator_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 与审批者不同主体的财务操作人 | 赋值：受审发起人；规则：FK | IX组成列；FK组成列 |
| `approver_operator_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 独立真实主体，不得自批 | 赋值：受审审批人；规则：FK且!=actor | IX组成列；FK组成列 |
| `origin_entry_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 退款对应原收款分录，receipt分支必须NULL | 赋值：NULL；规则：FK/退款唯一 | UK组成列；FK组成列 |
| `billing_record_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 匹配收款/退款对应点数账单；差异收款/退回无入点为空 | 赋值：NULL；规则：FK | IX组成列；FK组成列 |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 管理执行稳定幂等命令 | 赋值：应用显式；规则：U tenant/command | UK组成列 |
| `request_hash` | BINARY(32) | 否 | 未声明DB默认 | 原证据/金额/交易/批准意图hash | 赋值：应用显式；规则：异hash拒绝 | — |
| `settlement_slot` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | kind为receipt/refund时取kind，否则NULL；限制订单仅一次入点及全额退款 | 赋值：STORED生成；规则：U tenant/order/slot | UK组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 不可变分录创建时间 | 赋值：应用UTC；规则：UTC微秒 | IX组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `entry_id` |
| `uk_cash_entry_scope` | UK | `tenant_id, entry_id` |
| `uk_cash_entry_transaction` | UK | `merchant_ref, external_transaction_id` |
| `uk_cash_entry_operation` | UK | `admin_operation_id` |
| `uk_cash_entry_command` | UK | `tenant_id, command_id` |
| `uk_cash_entry_settlement` | UK | `tenant_id, order_id, settlement_slot` |
| `uk_cash_entry_refund_origin` | UK | `tenant_id, origin_entry_id` |
| `idx_cash_entry_page` | IX | `tenant_id, order_id, created_at, entry_id` |
| `idx_cash_entry_fk_427` | IX | `actor_operator_id` |
| `idx_cash_entry_fk_428` | IX | `approver_operator_id` |
| `idx_cash_entry_fk_430` | IX | `tenant_id, billing_record_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_cash_entry_rel426` / REL-426 | `admin_operation_id` → [account_admin_operation](account.md#account_admin_operation).`operation_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_cash_entry_rel427` / REL-427 | `actor_operator_id` → [account_platform_operator](account.md#account_platform_operator).`operator_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_cash_entry_rel428` / REL-428 | `approver_operator_id` → [account_platform_operator](account.md#account_platform_operator).`operator_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_cash_entry_rel425` / REL-425 | `tenant_id, order_id` → [account_recharge_order](account.md#account_recharge_order).`tenant_id, order_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：批内延迟ALTER |
| `fk_account_cash_entry_rel429` / REL-429 | `tenant_id, origin_entry_id` → [account_cash_entry](account.md#account_cash_entry).`tenant_id, entry_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：批内延迟ALTER |
| `fk_account_cash_entry_rel430` / REL-430 | `tenant_id, billing_record_id` → [account_billing_record](account.md#account_billing_record).`tenant_id, bill_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[account_recharge_order](account.md#account_recharge_order)（REL-420，`fk_account_recharge_order_rel420`）；[account_recharge_order](account.md#account_recharge_order)（REL-421，`fk_account_recharge_order_rel421`）；[account_recharge_order](account.md#account_recharge_order)（REL-422，`fk_account_recharge_order_rel422`）；[account_cash_entry](account.md#account_cash_entry)（REL-429，`fk_account_cash_entry_rel429`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- 分录只追加，金额/凭证/发生时间/原交易不更新；错误先停资金准入，按受审银行对账和专门更正流程处理，不删除或伪造冲账。
- receipt/refund必须billing_record_id非NULL；unmatched_receipt/unmatched_refund必须NULL，不虚构点数。退款必须origin_entry_id，金额/币种/merchant与原收款一致；原收款必须NULL，不允许退款再退款。
- settlement_slot仅receipt/refund生成，差异款NULL；origin_entry_id唯一保证各真实收款只退一次。现金方向receipt/unmatched_receipt为入，refund/unmatched_refund为出。
- 操作人!=审批者，双方真实MFA/岗位按27；交易流水去重跨tenant订单，冲突仅安全错误不泄露别的租户。
- 完整事务/状态/API以25§21和31§20为准；受审SecretRef/外部凭证档案不保存明文凭据或任意URL。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_configuration_binding"></a>

## account_configuration_binding — 受控配置生效绑定及版本守卫（account 实例）

**表含义**：每owner/key/scope一行，锁定分配草稿序号与当前活动版本。

**逻辑定义**：DBT-088；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行117）；**字段数**：16。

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
| `idx_account_configuration_binding_e161724` | IX | `owner_code, config_key, scope_key` |
| `uk_account_configuration_binding_e161724` | UK | `owner_code, config_key, scope_key` |
| `idx_account_configuration_binding_3e31b71` | IX | `owner_code, config_key, scope_key, active_version_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_configuration_binding_rel394` / REL-394 | `owner_code, config_key, scope_key, active_version_id` → [account_configuration_version](account.md#account_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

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


<a id="account_configuration_version"></a>

## account_configuration_version — 受控配置文档版本（account 实例）

**表含义**：仅承载无既有专属实体的配置项，不复制价格/模型/Prompt/业务树真值。

**逻辑定义**：DBT-087；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行88）；**字段数**：21。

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
| `idx_account_configuration_version_e161724` | IX | `owner_code, config_key, scope_key` |
| `uk_account_configuration_version_106c04f` | UK | `owner_code, config_key, scope_key, version_no` |
| `uk_account_configuration_version_263ea5c` | UK | `owner_code, config_key, scope_key, config_version_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[account_configuration_binding](account.md#account_configuration_binding)（REL-394，`fk_account_configuration_binding_rel394`）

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


<a id="account_customer_invitation"></a>

## account_customer_invitation — 客户团队一次性邀请

**表含义**：受控开通/加入租户，不等于付费会员等级。

**逻辑定义**：DBT-086；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行348）；**字段数**：18。

**生命周期**：停用与审计保留，禁止随成员删除级联清理。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`invitation_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `invitation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 邀请标识 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 邀请目标租户 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `invitee_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 已有账号的绑定对象；新账号待领取创建时可空 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `invitee_login_name` | VARCHAR(191) | 否 | 未声明DB默认 | 经规范化验证的预期登录名；不凭此自动合并已有身份 | 赋值：无；由应用显式写入；规则：与account.account_name使用相同规范化/长度规则；不因同名自动合并账号 | — |
| `role_code` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目标客户角色 | 赋值：无；由应用显式写入；规则：允许值：admin, planner, editor, viewer | — |
| `scope_grants` | JSON | 否 | 未声明DB默认 | JS-19：拟授workspace/library/node范围和include_descendants，领取前重验 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `token_hash` | BINARY(32) | 否 | 未声明DB默认 | CSPRNG至少256位邀请token的SHA256；不保存原token | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 邀请状态 | 赋值：无；由应用显式写入；规则：允许值：pending, accepted, revoked, expired | IX组成列 |
| `expires_at` | DATETIME(6) | 否 | 未声明DB默认 | 默认创建后72小时，过期即拒绝 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `created_by_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 租户管理员发起时的客户account | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `created_by_operator_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 受控平台首位管理员开通时的工作人员 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `accepted_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 成功领取的客户account；现有账号须先认证且匹配 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `accepted_membership_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 成功创建或确认的成员关系 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `accepted_at` | DATETIME(6) | 是 | NULL | 一次性领取提交时间 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC更新时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 本行乐观锁版本 | 赋值：1；规则：本表规则及关联约束 | — |
| `created_by_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 仅受控离线首租户初始化服务；不能由公共API自报 | 赋值：NULL；规则：创建者account/operator/service恰一非空；bootstrap服务身份/一次性Secret只可开首次租户管理员邀请，写security_audit，不直接设默认口令 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `invitation_id` |
| `idx_customer_invitation_da8c6ef` | IX | `tenant_id` |
| `idx_customer_invitation_d10f32d` | IX | `invitee_account_id` |
| `idx_customer_invitation_e5ed966` | IX | `created_by_account_id` |
| `idx_customer_invitation_3736cc0` | IX | `accepted_account_id` |
| `idx_customer_invitation_6730906` | IX | `created_by_operator_id` |
| `idx_customer_invitation_de69d64` | IX | `tenant_id, accepted_membership_id` |
| `uk_customer_invitation_5acad6a` | UK | `token_hash` |
| `idx_customer_invitation_16ca453` | IX | `tenant_id, status, expires_at` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_customer_invitation_rel376` / REL-376 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_customer_invitation_rel377` / REL-377 | `invitee_account_id` → [account_account](account.md#account_account).`account_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_customer_invitation_rel378` / REL-378 | `created_by_account_id` → [account_account](account.md#account_account).`account_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_customer_invitation_rel379` / REL-379 | `accepted_account_id` → [account_account](account.md#account_account).`account_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_customer_invitation_rel380` / REL-380 | `created_by_operator_id` → [account_platform_operator](account.md#account_platform_operator).`operator_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_customer_invitation_rel381` / REL-381 | `tenant_id, accepted_membership_id` → [account_membership](account.md#account_membership).`tenant_id, membership_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- 创建者account/operator/service恰一非空；operator为受控平台开通，service仅受权离线首租户初始化，不提供网络通用bootstrap或代登录/重置他人口令。
- 领取前重验租户/邀请/创建者当前权限、角色与资源范围；新账号设置口令并建membership同UoW，existing account需先认证且精确匹配。
- 同token并发领取只有一次成功；幂等返回原结果，不重复创建账号/成员，不自动越权扩大既有角色。
- token仅通过可信一次性交付，前端从URL fragment读入内存后移除，POST JSON提交，不写access日志/localStorage/第三方分析。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_dead_letter"></a>

## account_dead_letter — 本域死信（account 实例）

**表含义**：投递/任务失败后的安全重放证据与审批命令。

**逻辑定义**：DBT-068；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行142）；**字段数**：27。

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
| `idx_account_dead_letter_03c2356` | IX | `tenant_id, library_id, created_at, dead_id` |
| `uk_account_dead_letter_412e759` | UK | `scope_key, source_service, consumer_name, source_message_id` |
| `idx_account_dead_letter_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="account_idempotency_record"></a>

## account_idempotency_record — 命令幂等记录（account 实例）

**表含义**：请求hash与结果/unknown，防API重试重复副作用。

**逻辑定义**：DBT-069；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行177）；**字段数**：18。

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
| `uk_account_idempotency_record_a7ba3e7` | UK | `scope_key, caller_service, operation, key_hash` |
| `idx_account_idempotency_record_d9a78ec` | IX | `status, lease_until` |
| `idx_account_idempotency_record_2d21d1c` | IX | `expires_at` |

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


<a id="account_inbox_receipt"></a>

## account_inbox_receipt — 消费去重回执（account 实例）

**表含义**：本域消费事件与业务改动同事务去重。

**逻辑定义**：DBT-070；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行203）；**字段数**：14。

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
| `uk_account_inbox_receipt_7899add` | UK | `scope_key, source_service, consumer_name, event_id` |
| `idx_account_inbox_receipt_04554ae` | IX | `status, created_at` |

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


<a id="account_membership"></a>

## account_membership — 租户成员

**表含义**：账号在一个租户的角色、启用状态与权限版本。

**逻辑定义**：DBT-004；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行327）；**字段数**：9。

**生命周期**：撤销及时阻断后续操作。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`membership_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `membership_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户成员主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 登录账号标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `role_code` | VARCHAR(64) | 否 | 未声明DB默认 | 成员角色编码；租户成员的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：active, suspended, revoked | IX组成列 |
| `permission_version` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 成员权限版本；租户成员的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `membership_id` |
| `uk_membership_47227cf` | UK | `tenant_id, membership_id` |
| `uk_membership_e8d96f8` | UK | `tenant_id, account_id` |
| `idx_membership_0ddeafe` | IX | `account_id, status` |
| `idx_membership_da8c6ef` | IX | `tenant_id` |
| `idx_membership_54115ee` | IX | `account_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_membership_rel105` / REL-105 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_membership_rel176` / REL-176 | `account_id` → [account_account](account.md#account_account).`account_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[account_customer_invitation](account.md#account_customer_invitation)（REL-381，`fk_account_customer_invitation_rel381`）；[account_membership_scope](account.md#account_membership_scope)（REL-177，`fk_account_membership_scope_rel177`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- tenant_id/account_id同域FK；一个账号可属于多个租户，旧account.role不自动扩权。
- 变更角色/范围必须增加permission_version并发撤权事件，授权缓存不能永久使用旧版本。
- 客户role_code保持admin/planner/editor/viewer；admin显示为租户管理员，不是平台operator。移除/降权与角色矩阵更新必须保护最后一名有效管理员。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_membership_scope"></a>

## account_membership_scope — 成员资源授权

**表含义**：成员可访问的workspace/library及动作白名单。

**逻辑定义**：DBT-005；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行385）；**字段数**：11。

**生命周期**：到期/撤权即失效并传播。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`grant_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `grant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 成员资源授权主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `membership_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户成员标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `resource_type` | VARCHAR(32) | 否 | 未声明DB默认 | 引用资源类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：workspace, library, business_node | UK组成列；IX组成列 |
| `resource_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 按resource_type解释的资源标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列 |
| `actions` | JSON | 否 | 未声明DB默认 | 授权动作白名单；成员资源授权的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `expires_at` | DATETIME(6) | 是 | NULL | 过期时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `include_descendants` | BOOL | 否 | 0 | 是否覆盖目标节点的后代；默认不扩大权限 | 赋值：0；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `grant_id` |
| `uk_membership_scope_ae15ed7` | UK | `tenant_id, grant_id` |
| `uk_membership_scope_5992cb3` | UK | `tenant_id, membership_id, resource_type, resource_id` |
| `idx_membership_scope_755e329` | IX | `tenant_id, resource_type, resource_id` |
| `idx_membership_scope_da8c6ef` | IX | `tenant_id` |
| `idx_membership_scope_47227cf` | IX | `tenant_id, membership_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_membership_scope_rel106` / REL-106 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_membership_scope_rel177` / REL-177 | `tenant_id, membership_id` → [account_membership](account.md#account_membership).`tenant_id, membership_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- workspace/library/business_node授权均须同tenant并由对应owner核验。include_descendants=false只覆盖该资源自身，true才覆盖后代。
- 角色能力与资源grant取交集；库root只覆盖库公共资源时使用library grant且include_descendants=false；公司节点含后代可授权其品牌/产品，不自动获得兄弟或库公共素材。
- 权限缓存同时绑定membership.permission_version和asset的authz_revision，路径移动/停用触发失效；拒绝时不能回落整库查询。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_notification"></a>

## account_notification — 用户通知

**表含义**：业务事件转换成用户可读通知，非任务状态权威。

**逻辑定义**：DBT-006；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行491）；**字段数**：18。

**生命周期**：按用户授权/通知保留期清理。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`notification_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `notification_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 用户通知主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列；IX组成列 |
| `account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 登录账号标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `library_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：资源通知有库则库/node齐全；合法账户/成员/账本通知可无库，scope由事件与收件人当前授权确定，不伪造第一产品 | IX组成列 |
| `ntype` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 通知类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：task_done, task_failed, audit_rejected, publish_failed, sync_failed, info | — |
| `title` | VARCHAR(255) | 否 | 未声明DB默认 | 标题；用户通知的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `target_url` | VARCHAR(1024) | 否 | 未声明DB默认 | 服务端白名单站内路由，禁止任意外部地址/脚本链接 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `is_read` | TINYINT(1) | 否 | 0 | 是否已读；用户通知的业务字段 | 赋值：0；规则：只能0或1 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 创建时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `source_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源业务拥有模块的规范编码，必须来自认证事件信封而非用户字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `source_event_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 来源侧事件标识；用户通知的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `read_at` | DATETIME(6) | 是 | NULL | 通知已读时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `business_node_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断 | 赋值：NULL；规则：资源通知有库则库/node齐全；合法账户/成员/账本通知可无库，scope由事件与收件人当前授权确定，不伪造第一产品 | IX组成列 |
| `body` | TEXT | 是 | 未声明DB默认 | 站内通知纯文本正文；上限2048字符，不含原token/密码/客户原文 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `configuration_refs` | JSON | 否 | 未声明DB默认 | 实际使用的通知模板配置owner/key/版本/hash快照；首次消费事件固定 | 赋值：无DB默认；应用显式[]或已验证refs；规则：重投不重渲染/重复发送；旧通知不被新模板改写，未用动态模板可显式[] | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `notification_id` |
| `uk_notification_eeeb859` | UK | `tenant_id, notification_id` |
| `idx_notification_1047d87` | IX | `tenant_id, library_id, created_at, notification_id` |
| `idx_notification_da8c6ef` | IX | `tenant_id` |
| `idx_notification_1f110c1` | IX | `tenant_id, workspace_id` |
| `idx_notification_54115ee` | IX | `account_id` |
| `uk_notification_b81f717` | UK | `tenant_id, account_id, source_service, source_event_id` |
| `idx_notification_922354d` | IX | `tenant_id, library_id, business_node_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_notification_rel011` / REL-011 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_notification_rel012` / REL-012 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_notification_rel179` / REL-179 | `account_id` → [account_account](account.md#account_account).`account_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

| 关系ID | 本表列 → 拥有模块的目标列 | 设计基数 |
| --- | --- | --- |
| REL-013 | `tenant_id, library_id` → [asset_library](asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-322 | `tenant_id, library_id, business_node_id` → [asset_business_node](asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |

### 应用规则与保留边界

- 一条来源事件对同一recipient去重，已读只由本人授权操作；target_url只允许站内合法路由。
- business_node_id是本库层级作用域；聚合根写入前验证当前路径/授权，子表由同域权威父对象或授权快照继承，禁止客户端单改。公司/品牌/产品由profile_kind解析。
- 仅已注册站内事件；收件人由业务权限决定，模板不可改受众/发原token。platform_operator待办读取admin_operation，不把后台人员塞入客户notification。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_outbox_event"></a>

## account_outbox_event — 可靠发件箱（account 实例）

**表含义**：业务同事务记录工作派发或跨模块事件，分别交Celery Redis Broker（内层签名V3）或本地目标Inbox处理器。

**逻辑定义**：DBT-071；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行224）；**字段数**：24。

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
| `idx_account_outbox_event_6105863` | IX | `tenant_id, library_id, created_at, event_id` |
| `uk_account_outbox_event_b76c6d7` | UK | `scope_key, aggregate_type, aggregate_id, aggregate_revision, event_type` |
| `idx_account_outbox_event_566d541` | IX | `status, available_at, event_id` |
| `idx_account_outbox_event_d9a78ec` | IX | `status, lease_until` |
| `idx_account_outbox_event_922354d` | IX | `tenant_id, library_id, business_node_id` |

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


<a id="account_platform_operator"></a>

## account_platform_operator — 平台工作人员身份

**表含义**：独立平台realm的受信OIDC身份与岗位；不复用客户admin权限。

**逻辑定义**：DBT-084；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行258）；**字段数**：12。

**生命周期**：停用与审计保留，禁止随成员删除级联清理。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`operator_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `operator_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 平台工作人员主键 | 赋值：无；由应用显式写入；规则：PK；本表规则及关联约束 | PK |
| `linked_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 可选人工受控关联客户account；不按邮箱同名自动绑定 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `oidc_issuer` | VARCHAR(512) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 已配置受信IdP issuer，精确匹配 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `oidc_subject` | VARCHAR(255) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | OIDC稳定subject；必须与issuer联合识别 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `display_name` | VARCHAR(255) | 否 | 未声明DB默认 | 工作身份展示名 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `role_codes` | JSON | 否 | 未声明DB默认 | JS-19：平台注册岗位白名单集合，不来自客户role_capability | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 工作人员状态 | 赋值：无；由应用显式写入；规则：允许值：pending, active, suspended, revoked | — |
| `permission_version` | BIGINT UNSIGNED | 否 | 1 | 岗位/停用变更版本，后台会话每次复核 | 赋值：1；规则：本表规则及关联约束 | — |
| `last_login_at` | DATETIME(6) | 是 | NULL | 最近一次通过MFA并建立后台会话时间 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC创建时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | UTC更新时间 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 本行乐观锁版本 | 赋值：1；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `operator_id` |
| `uk_platform_operator_3129330` | UK | `oidc_issuer, oidc_subject` |
| `idx_platform_operator_4430c32` | IX | `linked_account_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_platform_operator_rel372` / REL-372 | `linked_account_id` → [account_account](account.md#account_account).`account_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[account_admin_operation](account.md#account_admin_operation)（REL-373，`fk_account_admin_operation_rel373`）；[account_admin_operation](account.md#account_admin_operation)（REL-374，`fk_account_admin_operation_rel374`）；[account_customer_invitation](account.md#account_customer_invitation)（REL-380，`fk_account_customer_invitation_rel380`）；[account_cash_entry](account.md#account_cash_entry)（REL-427，`fk_account_cash_entry_rel427`）；[account_cash_entry](account.md#account_cash_entry)（REL-428，`fk_account_cash_entry_rel428`）；[account_billing_record](account.md#account_billing_record)（REL-383，`fk_account_billing_record_rel383`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- UNIQUE(oidc_issuer,oidc_subject)；平台身份必须受控离线bootstrap或经平台岗位审批开通，禁止客户自助注册成工作人员。
- role_codes仅platform_admin/platform_ops/platform_finance/platform_auditor，动作权限由代码注册；岗位绑定变更经过admin_operation。
- 不存平台口令/MFA种子/OIDC token/client_secret；IdP或MFA合同未验收时不签发后台会话。
- 客户admin/付费状态不产生平台权限；工作人员默认不获得客户素材/Token/正文读取权。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_points_account"></a>

## account_points_account — 客户点数账户

**表含义**：tenant或workspace点数总额/预约额，余额=总额减预约。

**逻辑定义**：DBT-007；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行524）；**字段数**：10。

**生命周期**：账本守恒，关闭租户也不级联删除。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`points_account_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | 未声明DB默认 | 所属工作空间；跨域逻辑引用sparkrise.account_workspace | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `points_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 客户点数账户主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `scope_kind` | VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 范围类别；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：tenant, workspace | UK组成列 |
| `scope_key` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 归一范围键；客户点数账户的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `total_points` | BIGINT | 否 | 未声明DB默认 | 点数账户总额；客户点数账户的业务字段；单位整数点，不与货币直接相加 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `reserved_points` | BIGINT | 否 | 未声明DB默认 | 预约点数；客户点数账户的业务字段；单位整数点，不与货币直接相加 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `points_account_id` |
| `uk_points_account_f4dde40` | UK | `tenant_id, points_account_id` |
| `idx_points_account_da8c6ef` | IX | `tenant_id` |
| `idx_points_account_1f110c1` | IX | `tenant_id, workspace_id` |
| `uk_points_account_e7f07b3` | UK | `tenant_id, scope_kind, scope_key` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_points_account_rel006` / REL-006 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_points_account_rel007` / REL-007 | `tenant_id, workspace_id` → [account_workspace](account.md#account_workspace).`tenant_id, workspace_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[account_recharge_order](account.md#account_recharge_order)（REL-417，`fk_account_recharge_order_rel417`）；[account_points_reservation](account.md#account_points_reservation)（REL-181，`fk_account_points_reservation_rel181`）；[account_billing_record](account.md#account_billing_record)（REL-182，`fk_account_billing_record_rel182`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- scope_kind=tenant时workspace_id必须NULL且scope_key=tenant_id；workspace时workspace_id非空且scope_key=workspace_id。
- total_points>=reserved_points>=0；可用余额=total-reserved。固定锁顺序账户→预约，不能Redis锁代替账户事务。
- 新账户初始总点数0；赠点/补点由唯一已批准admin_operation与不可变grant/adjustment账单入账，禁止直接改total。对账累计包含新增操作类型。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_points_reservation"></a>

## account_points_reservation — 点数预约

**表含义**：父业务run的一次点数占用、结算或释放。

**逻辑定义**：DBT-008；**所属模块**：account；**初始化批次**：[ddl-DB-03.sql](../ddl-DB-03.sql)（建表说明起始行18）；**字段数**：15。

**生命周期**：未知结果不按TTL盲退，不能覆盖历史。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`reservation_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `reservation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 点数预约主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `points_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 点数账户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `owner_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 业务拥有模块；点数预约的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `owner_run_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 拥有该动作的根标识；业务域为run_id，account全额现金退款为授权admin_operation.operation_id，不伪造account workflow_run | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `request_hash` | BINARY(32) | 否 | 未声明DB默认 | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `reserved_points` | BIGINT | 否 | 未声明DB默认 | 预约点数；点数预约的业务字段；单位整数点，不与货币直接相加 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `settled_points` | BIGINT | 否 | 0 | 待完善注释；单位整数点，不与货币直接相加 | 赋值：0；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：reserved, settled, released | IX组成列 |
| `expires_at` | DATETIME(6) | 是 | 未声明DB默认 | 普通业务预约有效期；现金退款冻结不得按TTL自动释放，owner_service=account时必须NULL | 赋值：NULL仅account退款冻结，否则应用写UTC；规则：本表规则及关联约束 | IX组成列 |
| `resolved_at` | DATETIME(6) | 是 | NULL | 对账或告警闭环时间，UTC精确到微秒；原时区另列保存 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `reservation_id` |
| `uk_points_reservation_8b4704d` | UK | `tenant_id, reservation_id` |
| `uk_points_reservation_71fb88d` | UK | `tenant_id, owner_service, owner_run_id` |
| `uk_points_reservation_edcad8c` | UK | `tenant_id, command_id` |
| `idx_points_reservation_d5e123d` | IX | `status, expires_at` |
| `idx_points_reservation_da8c6ef` | IX | `tenant_id` |
| `idx_points_reservation_f4dde40` | IX | `tenant_id, points_account_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_points_reservation_rel109` / REL-109 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |
| `fk_account_points_reservation_rel181` / REL-181 | `tenant_id, points_account_id` → [account_points_account](account.md#account_points_account).`tenant_id, points_account_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[account_billing_record](account.md#account_billing_record)（REL-183，`fk_account_billing_record_rel183`）；[account_recharge_order](account.md#account_recharge_order)（REL-423，`fk_account_recharge_order_rel423`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- owner_service=account只用于26§12全额现金退款，owner_run_id为本次退款授权admin_operation.operation_id，expires_at=NULL；冻结至已证明退款成功结算或未转账取消补偿，unknown不自动释放。普通业务预约仍必须有有效期限，control按owner类型处理，不对所有expired记录盲释放。

- reserved_points>0；status=reserved或released时settled_points=0，status=settled时settled_points=reserved_points；本版只一次全额结算/全额释放，不做部分结算。reserved→settled/released单次条件更新，unknown外部结果不得因expires_at盲释放。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_recharge_order"></a>

## account_recharge_order — 现金购买点数订单

**表含义**：现金购买点数订单；首期线下公司转账/财务双人核验，非在线支付网关。

**逻辑定义**：DBT-092；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行2169）；**字段数**：25。

**生命周期**：资金和点数回执/对账按受审财务保留，不按普通HTTP幂等TTL删除。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`order_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `order_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 充值订单稳定ID；不透明，非自增 | 赋值：应用生成；规则：PK | PK；UK组成列；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 订单所属租户，客户不可自报绕过权限 | 赋值：可信上下文；规则：FK | UK组成列；IX组成列；FK组成列 |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 点数账户所属工作空间；租户级账户为空 | 赋值：NULL；规则：范围一致 | — |
| `points_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 实际入账或退款冻结的点数账户 | 赋值：应用显式；规则：FK | IX组成列；FK组成列 |
| `buyer_account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 创建订单客户账号；不得由body冒充 | 赋值：当前account；规则：FK | IX组成列；FK组成列 |
| `pricing_policy_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 接受时已激活pricing策略版本 | 赋值：应用显式；规则：FK | IX组成列；FK组成列 |
| `offer_id` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 策略内商品稳定键 | 赋值：应用显式；规则：非空白名单 | — |
| `offer_snapshot` | JSON | 否 | 未声明DB默认 | 冻结商品/点数/现金/币种/收款主体/有效期及配置hash，不存Secret | 赋值：无DB默认；规则：JS-23 | — |
| `cash_amount` | DECIMAL(20,6) | 否 | 未声明DB默认 | 客户应付现金；首期CNY精确到分，不与点数相加 | 赋值：应用显式；规则：>0且CNY小数<=2位 | — |
| `currency` | CHAR(3) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'CNY' | 冻结收款币种；不隐式汇兑 | 赋值：'CNY'；规则：首期CNY | — |
| `points` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 订单应入账/全额退款须回收的整数点数 | 赋值：应用显式；规则：>0 | — |
| `status` | VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin | 否 | 'awaiting_payment' | 订单受控状态，不等于银行已转账 | 赋值：'awaiting_payment'；规则：awaiting_payment/paid/refund_requested/refund_authorized/refund_unknown/refunded/cancelled/expired/manual_review | IX组成列 |
| `creation_command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 创建订单幂等命令，不因客户端重试换ID | 赋值：应用显式；规则：U tenant/command | UK组成列 |
| `request_hash` | BINARY(32) | 否 | 未声明DB默认 | 规范商品/账户/价格版本意图hash | 赋值：应用显式；规则：同键异hash冲突 | — |
| `expires_at` | DATETIME(6) | 否 | 未声明DB默认 | 订单支付有效期；初值接受后24h | 赋值：应用UTC；规则：不自动吞没晚到款 | IX组成列 |
| `paid_at` | DATETIME(6) | 是 | NULL | 真实匹配收款确认时间；未核款为空 | 赋值：NULL；规则：随receipt原子提交 | — |
| `receipt_entry_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本订单匹配收款资金分录；先建订单后建分录再回填 | 赋值：NULL；规则：FK可空 | IX组成列；FK组成列 |
| `refund_source_entry_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本次退款对应的原收款或差异收款分录 | 赋值：NULL；规则：FK可空 | IX组成列；FK组成列 |
| `refund_entry_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 已确认匹配订单全额退款资金分录 | 赋值：NULL；规则：FK可空 | IX组成列；FK组成列 |
| `refund_reservation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 已入点订单的全额退款点数冻结，差异收款退款为空 | 赋值：NULL；规则：FK可空 | IX组成列；FK组成列 |
| `refund_operation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 本次退款授权的受控管理操作，后续对账不覆盖此指针直到本次收敛 | 赋值：NULL；规则：FK可空 | IX组成列；FK组成列 |
| `refund_reason_code` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 受审退款原因码，不含客户原文 | 赋值：NULL；规则：注册值 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 订单CAS修订，不替代不可变资金分录 | 赋值：1；规则：>=1 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 订单创建时间 | 赋值：应用UTC；规则：UTC微秒 | IX组成列 |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 订单最近状态更新时间 | 赋值：应用UTC；规则：UTC微秒 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `order_id` |
| `uk_recharge_order_scope` | UK | `tenant_id, order_id` |
| `uk_recharge_order_command` | UK | `tenant_id, creation_command_id` |
| `idx_recharge_order_page` | IX | `tenant_id, points_account_id, created_at, order_id` |
| `idx_recharge_order_due` | IX | `status, expires_at, order_id` |
| `idx_recharge_order_fk_418` | IX | `buyer_account_id` |
| `idx_recharge_order_fk_419` | IX | `pricing_policy_id` |
| `idx_recharge_order_fk_420` | IX | `tenant_id, receipt_entry_id` |
| `idx_recharge_order_fk_421` | IX | `tenant_id, refund_source_entry_id` |
| `idx_recharge_order_fk_422` | IX | `tenant_id, refund_entry_id` |
| `idx_recharge_order_fk_423` | IX | `tenant_id, refund_reservation_id` |
| `idx_recharge_order_fk_424` | IX | `refund_operation_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_recharge_order_rel416` / REL-416 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_recharge_order_rel417` / REL-417 | `tenant_id, points_account_id` → [account_points_account](account.md#account_points_account).`tenant_id, points_account_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_recharge_order_rel418` / REL-418 | `buyer_account_id` → [account_account](account.md#account_account).`account_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_recharge_order_rel419` / REL-419 | `pricing_policy_id` → [account_business_policy](account.md#account_business_policy).`policy_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_recharge_order_rel424` / REL-424 | `refund_operation_id` → [account_admin_operation](account.md#account_admin_operation).`operation_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |
| `fk_account_recharge_order_rel420` / REL-420 | `tenant_id, receipt_entry_id` → [account_cash_entry](account.md#account_cash_entry).`tenant_id, entry_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：批内延迟ALTER |
| `fk_account_recharge_order_rel421` / REL-421 | `tenant_id, refund_source_entry_id` → [account_cash_entry](account.md#account_cash_entry).`tenant_id, entry_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：批内延迟ALTER |
| `fk_account_recharge_order_rel422` / REL-422 | `tenant_id, refund_entry_id` → [account_cash_entry](account.md#account_cash_entry).`tenant_id, entry_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：批内延迟ALTER |
| `fk_account_recharge_order_rel423` / REL-423 | `tenant_id, refund_reservation_id` → [account_points_reservation](account.md#account_points_reservation).`tenant_id, reservation_id` | [ddl-99-finalize.sql](../ddl-99-finalize.sql)：finalize补齐 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[account_cash_entry](account.md#account_cash_entry)（REL-425，`fk_account_cash_entry_rel425`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- 创建时价格/点数/收款主体快照不可变，收款/退款指针初始NULL，先建订单再插资金分录并在同UoW回填，避免非空循环。
- 退款金额只原匹配收款全额；已入点订单需先冻结全部购买点数。差异收款只原额退回，不入点、不制造赠点；非CNY/部分退款不在首期。
- paid/refunded只能由已提交资金分录和点数账单证明，申请/批准/未知不等于银行已支付。
- 完整事务/状态/API以25§21和31§20为准；受审SecretRef/外部凭证档案不保存明文凭据或任意URL。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_role_capability"></a>

## account_role_capability — 租户角色能力

**表含义**：四种兼容角色的能力矩阵，按租户授权而非前端角色猜测。

**逻辑定义**：DBT-009；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行408）；**字段数**：8。

**生命周期**：批准的权限变更留审计。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`role_capability_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 所属租户，来自可信服务上下文，不能用客户端自报值绕过授权 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `role` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 兼容角色编码；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：admin, planner, editor, viewer | UK组成列 |
| `capability` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 能力编码；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：brand_profile, asset_manage, plan_manage, content_edit, publish, data_view_export, account_manage, conversation_use | UK组成列 |
| `allowed` | TINYINT(1) | 否 | 未声明DB默认 | 是否允许该能力；租户角色能力的业务字段 | 赋值：无；由应用显式写入；规则：只能0或1 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `role_capability_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户角色能力主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `role_capability_id` |
| `uk_role_capability_e6b4b0e` | UK | `tenant_id, role_capability_id` |
| `idx_role_capability_da8c6ef` | IX | `tenant_id` |
| `uk_role_capability_b6fa71b` | UK | `tenant_id, role, capability` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_role_capability_rel005` / REL-005 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- UNIQUE(tenant_id,role,capability)，role只取四种兼容角色；缺能力默认拒绝。成员范围由membership_scope限制，不把角色名当全机构万能权限。
- account_manage为admin保护能力且保留最后有效admin。四客户角色有固定能力上限：admin为八项；planner为除account_manage外七项；editor仅asset_manage/content_edit/conversation_use；viewer仅data_view_export。租户配置只能在上限内收紧，不能给viewer业务写/付费计算或配置出平台权限；新增角色语义须另审。
- conversation_use控制新对话/发送/报价/复制预览；默认admin/planner/editor允许且只能在各自上限内收紧，viewer无此能力。本人历史/安全/私聊清理按owner/current scope，不因只读角色允许写其他业务。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_security_audit"></a>

## account_security_audit — 安全操作审计

**表含义**：身份、授权、密钥/高风险操作的最小化证据。

**逻辑定义**：DBT-010；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行425）；**字段数**：19。

**生命周期**：追加不可变，保留期按合规确认。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`audit_event_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `audit_event_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 安全操作审计主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；IX组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `actor_type` | VARCHAR(32) | 否 | 未声明DB默认 | 审计主体类型；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：account, service, anonymous, platform_operator | — |
| `actor_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 操作主体标识，由actor_type解释；匿名主体使用不可识别的请求关联标识 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `service_code` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 可信执行服务；安全操作审计的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `action` | VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 操作动作；安全操作审计的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `target_type` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 目标对象类型；安全操作审计的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `target_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 带target_type的目标业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `decision` | VARCHAR(16) | 否 | 未声明DB默认 | 授权或安全判定；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：allow, deny, error | — |
| `reason_code` | VARCHAR(64) | 否 | 未声明DB默认 | 原因编码；安全操作审计的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `trace_id` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 链路追踪标识；安全操作审计的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | IX组成列 |
| `command_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `evidence_hash` | BINARY(32) | 是 | NULL | SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容 | 赋值：NULL；规则：本表规则及关联约束 | — |
| `safe_metadata` | JSON | 否 | 未声明DB默认 | 白名单脱敏元数据；安全操作审计的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL | 赋值：无DB默认；应用按schema写入；规则：本表规则及关联约束 | — |
| `occurred_at` | DATETIME(6) | 否 | 未声明DB默认 | 业务事件发生时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `target_owner_service` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 被审计业务对象拥有服务；无法确认的拒绝请求可为空，不据此跨域读取 | 赋值：NULL；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `audit_event_id` |
| `idx_security_audit_1625129` | IX | `tenant_id, occurred_at, audit_event_id` |
| `idx_security_audit_d55e314` | IX | `trace_id` |
| `idx_security_audit_da8c6ef` | IX | `tenant_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_security_audit_rel165` / REL-165 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- tenant可NULL用于失败登录/平台管理；actor匿名标识不放原始用户口令/IP原文。安全关键操作按策略决定审计不可用时是否拒绝。
- 平台操作actor_type=platform_operator，actor_id=operator_id，记录admin_operation/双方摘要和最小结果；不存OIDC token/原邀请token/客户正文。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_tenant"></a>

## account_tenant — 租户

**表含义**：机构/客户隔离根及暂停/关闭状态。

**逻辑定义**：DBT-011；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行314）；**字段数**：7。

**生命周期**：软关闭，保留合规必要证据。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`tenant_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；IX组成列 |
| `name` | VARCHAR(255) | 否 | 未声明DB默认 | 名称；租户的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：active, suspended, closed | IX组成列 |
| `settings_version` | BIGINT UNSIGNED | 否 | 未声明DB默认 | 租户设置版本；租户的业务字段 | 赋值：无；由应用显式写入；规则：非负；业务序号/版本从1开始 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `tenant_id` |
| `idx_tenant_7070815` | IX | `status, tenant_id` |

### 物理外键（数据库约束）

本表没有向外的物理FK；逻辑引用仍须校验。

**被哪些表物理引用**：[account_membership](account.md#account_membership)（REL-105，`fk_account_membership_rel105`）；[account_customer_invitation](account.md#account_customer_invitation)（REL-376，`fk_account_customer_invitation_rel376`）；[account_membership_scope](account.md#account_membership_scope)（REL-106，`fk_account_membership_scope_rel106`）；[account_role_capability](account.md#account_role_capability)（REL-005，`fk_account_role_capability_rel005`）；[account_security_audit](account.md#account_security_audit)（REL-165，`fk_account_security_audit_rel165`）；[account_workspace](account.md#account_workspace)（REL-104，`fk_account_workspace_rel104`）；[account_notification](account.md#account_notification)（REL-011，`fk_account_notification_rel011`）；[account_points_account](account.md#account_points_account)（REL-006，`fk_account_points_account_rel006`）；[account_recharge_order](account.md#account_recharge_order)（REL-416，`fk_account_recharge_order_rel416`）；[account_billing_record](account.md#account_billing_record)（REL-008，`fk_account_billing_record_rel008`）；[account_points_reservation](account.md#account_points_reservation)（REL-109，`fk_account_points_reservation_rel109`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界



上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_token_revocation"></a>

## account_token_revocation — 令牌吊销

**表含义**：签发域+jti的吊销与到期时间，不存完整token。

**逻辑定义**：DBT-012；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行453）；**字段数**：10。

**生命周期**：到期并过重放窗口后清理。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`revocation_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `jti` | VARCHAR(255) | 否 | 未声明DB默认 | 签发方令牌ID；必须结合issuer唯一，不存完整JWT | 赋值：无；由可信调用上下文/父记录写入；规则：本表规则及关联约束 | UK组成列 |
| `account_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 登录账号标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：NULL；规则：本表规则及关联约束 | IX组成列；FK组成列 |
| `revoked_at` | DATETIME(6) | 否 | 未声明DB默认 | 撤销时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `issuer` | VARCHAR(255) | 否 | 未声明DB默认 | 令牌签发域；令牌吊销的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列 |
| `expires_at` | DATETIME(6) | 否 | 未声明DB默认 | 过期时间，UTC精确到微秒；原时区另列保存 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | IX组成列 |
| `reason_code` | VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 原因编码；令牌吊销的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `revocation_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 吊销记录主键；签发域+jti另有唯一约束 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `revocation_id` |
| `idx_token_revocation_54115ee` | IX | `account_id` |
| `uk_token_revocation_32322e5` | UK | `issuer, jti` |
| `idx_token_revocation_2d21d1c` | IX | `expires_at` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_token_revocation_rel178` / REL-178 | `account_id` → [account_account](account.md#account_account).`account_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：无DDL物理入向引用。

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界



上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。


<a id="account_workspace"></a>

## account_workspace — 工作空间

**表含义**：旧技术project的目标映射，不等于界面项目library。

**逻辑定义**：DBT-013；**所属模块**：account；**初始化批次**：[ddl-DB-01.sql](../ddl-DB-01.sql)（建表说明起始行472）；**字段数**：9。

**生命周期**：停用保留映射与历史。

**存储**：InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci；字符列有独立字符集/排序规则时以下列定义为准。

**主键**：`workspace_id`。

### 全部字段

“未声明DB默认”不等于自动写入0/空JSON；应用赋值说明与DB默认分别列出。生成列未显式声明NULL约束时不从设计非空意图推断DDL强制NOT NULL。

| 字段 | 类型/字符集 | 可空（DDL） | DB默认/生成表达式 | 字段含义（SQL COMMENT） | 应用赋值与业务规则 | 键 |
| --- | --- | --- | --- | --- | --- | --- |
| `workspace_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 工作空间主键；由应用生成稳定不透明ID，禁止复用显示名称 | 赋值：应用生成；非自增；规则：PK；本表规则及关联约束 | PK；UK组成列 |
| `tenant_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 否 | 未声明DB默认 | 租户标识；来源/约束见本表关系项，从明确的授权上下文取得 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | UK组成列；IX组成列；FK组成列 |
| `legacy_project_id` | VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin | 是 | NULL | 旧技术项目标识；工作空间的业务字段；预留导入映射，新站不填也不作为授权或业务主键 | 赋值：NULL；规则：本表规则及关联约束 | UK组成列 |
| `name` | VARCHAR(255) | 否 | 未声明DB默认 | 名称；工作空间的业务字段 | 赋值：无；由应用显式写入；规则：本表规则及关联约束 | — |
| `status` | VARCHAR(16) | 否 | 未声明DB默认 | 本表受控业务状态；具体允许值见本行枚举规则 | 赋值：无；由应用显式写入；规则：允许值：enabled, disabled | IX组成列 |
| `created_at` | DATETIME(6) | 否 | 未声明DB默认 | 记录创建时间，UTC，由受控服务写入 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `updated_at` | DATETIME(6) | 否 | 未声明DB默认 | 最近修改时间，UTC；不可变记录保持创建时值 | 赋值：无DB默认；应用写UTC时间；规则：本表规则及关联约束 | — |
| `revision` | BIGINT UNSIGNED | 否 | 1 | 行修订号；条件更新时比较旧值并递增，不等于业务历史版本号 | 赋值：1；规则：非负；业务序号/版本从1开始 | — |
| `description` | LONGTEXT | 是 | 未声明DB默认 | 工作空间说明，保留旧project.description原文 | 赋值：NULL；规则：本表规则及关联约束 | — |

### 实际主键与索引

复合UK保证整组列唯一，不表示每列单独唯一；NULL分支与生成键仍按应用规则核验。以下只列DDL实际声明项，不复制设计中被主键覆盖的冗余候选索引。

| 名称 | 类型 | 列顺序 |
| --- | --- | --- |
| PRIMARY | PK | `workspace_id` |
| `uk_workspace_1f110c1` | UK | `tenant_id, workspace_id` |
| `uk_workspace_454cb3b` | UK | `legacy_project_id` |
| `idx_workspace_4c04bbf` | IX | `tenant_id, status` |
| `idx_workspace_da8c6ef` | IX | `tenant_id` |

### 物理外键（数据库约束）

| 约束/关系ID | 本表列 → 父表列 | 安装位置 |
| --- | --- | --- |
| `fk_account_workspace_rel104` / REL-104 | `tenant_id` → [account_tenant](account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](../ddl-DB-01.sql)：建表内 |

上述FK均ON DELETE RESTRICT / ON UPDATE RESTRICT，存在校验不替代租户授权。

**被哪些表物理引用**：[account_notification](account.md#account_notification)（REL-012，`fk_account_notification_rel012`）；[account_points_account](account.md#account_points_account)（REL-007，`fk_account_points_account_rel007`）；[account_billing_record](account.md#account_billing_record)（REL-009，`fk_account_billing_record_rel009`）

### 逻辑引用（应用维护，不创建FK）

无本表静态出向LR定义；多态/数组引用仍按类型、当前授权和固定版本核验，不能凭ID直接跨模块查表。

### 应用规则与保留边界

- legacy_project_id可空供新建工作空间；本轮假设旧源schema唯一，跨多个旧系统导入时改由entity_ownership_map完整来源元组映射。

上列规则为设计约束，当前DDL未声明CHECK；必须由应用、唯一键/FK和相应测试共同落实。运行实现是否全部符合，未在本次文档任务验证。
