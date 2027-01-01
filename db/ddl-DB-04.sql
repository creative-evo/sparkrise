-- SparkRise v2 · 数据库 DDL（DB-04）
--
-- ⚠️ **本文件由 tools/schema/gen_ddl.py 从 deliverables/26 自动生成，请勿手改。**
--     修改字段请改 26 号文档，然后重跑：
--       python tools/schema/gen_ddl.py --batch DB-04
--
-- 依据：26 §2（统一字段规则）、§3.1（表清单）、§5781（DDL 口径）
-- 单库：sparkrise（九模块表以 account_/asset_/ 前缀区分，非 9 个 schema）
--
-- 本批：DB-04
-- 表数：21
-- 外键：22
-- 源文档 SHA256 前 16 位：73989f964a8ca564

SET NAMES utf8mb4;
USE `sparkrise`;

-- DBT-089 sparkrise.conversation_conversation（用户私有对话）
--   用户私有对话的单一权威，任意客户/平台角色均不得越过唯一owner校验。
CREATE TABLE IF NOT EXISTS `conversation_conversation` (
  `conversation_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '私有对话不透明主键',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '租户边界，来自customer可信上下文',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '固定工作空间，必须仍有有效成员权限',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '固定素材库，不能把同租户视作对话共享',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '固定业务节点；切库/切节点新建对话',
  `owner_account_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '唯一可见用户account_id；创建时取会话身份，永久不可转让/自报',
  `title` VARCHAR(200) NOT NULL COMMENT '本人手动标题；默认“新对话”，不自动以问题暴露在平台列表',
  `status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '对话生命周期；删除态禁止读取正文/新命令',
  `next_message_seq` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '会话锁内分配消息序号，禁止MAX+1',
  `next_turn_no` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '会话锁内分配轮次号',
  `privacy_epoch` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '删除/安全封锁递增，旧worker/流提交被拒绝',
  `scope_snapshot` JSON NOT NULL COMMENT 'JS-17固定上下文，快照不是当前授权',
  `deleted_at` DATETIME(6) NULL DEFAULT NULL COMMENT '用户删除立即不可见时间',
  `purge_after` DATETIME(6) NULL DEFAULT NULL COMMENT '清理截止；目标24小时，按真实恢复/备份政策验收',
  `purged_at` DATETIME(6) NULL DEFAULT NULL COMMENT '在线正文/事件/检查点清理完成证据，非备份彻底到期',
  `created_at` DATETIME(6) NOT NULL COMMENT 'UTC创建时间',
  `updated_at` DATETIME(6) NOT NULL COMMENT 'UTC更新时间',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '条件更新行版本，分配序号/状态更新均增加',
  PRIMARY KEY (`conversation_id`),
  UNIQUE KEY `uk_conversation_d426023` (`tenant_id`, `owner_account_id`, `conversation_id`),
  KEY `idx_conversation_a47d02e` (`tenant_id`, `owner_account_id`, `conversation_id`, `created_at`),
  KEY `idx_conversation_9719744` (`tenant_id`, `owner_account_id`, `updated_at`, `conversation_id`),
  KEY `idx_conversation_78790b3` (`status`, `purge_after`, `conversation_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-090 sparkrise.conversation_conversation_turn（私有对话轮次）
--   私有对话轮次的单一权威，任意客户/平台角色均不得越过唯一owner校验。
CREATE TABLE IF NOT EXISTS `conversation_conversation_turn` (
  `turn_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '私有对话轮次主键',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '租户边界，来自customer可信上下文',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '固定工作空间，必须仍有有效成员权限',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '固定素材库，不能把同租户视作对话共享',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '固定业务节点；切库/切节点新建对话',
  `owner_account_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '唯一可见用户account_id；创建时取会话身份，永久不可转让/自报',
  `conversation_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '父对话',
  `turn_no` BIGINT UNSIGNED NOT NULL COMMENT '父对话分配的轮次序号',
  `run_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本conversation域workflow_run，单轮一个父run',
  `request_hash` BINARY(32) NOT NULL COMMENT '绑定规范输入/本人/上下文/消息，禁止正文进入日志',
  `status` VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '业务投影由同域run原子推进；unknown占住活动轮槽',
  `active_conversation_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL COMMENT 'STORED生成列：status属于queued/running/unknown/cancel_requested时取conversation_id，否则NULL',
  `context_message_ids` JSON NOT NULL COMMENT 'JS-22固定本会话已提交前缀消息ID；不接受客户端任意history数组',
  `context_hash` BINARY(32) NOT NULL COMMENT '实际送模上下文规范hash及版本证据；不含密钥',
  `configuration_refs` JSON NOT NULL COMMENT 'JS-21固定本轮策略/model/prompt/workflow版本向量',
  `accepted_privacy_epoch` BIGINT UNSIGNED NOT NULL COMMENT '接受时对话privacy_epoch；付费前/提交前重验',
  `failure_code` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '安全公开错误码，无原文/工具栈',
  `created_at` DATETIME(6) NOT NULL COMMENT 'UTC创建时间',
  `updated_at` DATETIME(6) NOT NULL COMMENT 'UTC更新时间',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '条件更新行版本，分配序号/状态更新均增加',
  PRIMARY KEY (`turn_id`),
  UNIQUE KEY `uk_conversation_turn_02406b6` (`tenant_id`, `owner_account_id`, `conversation_id`, `turn_id`),
  KEY `idx_conversation_turn_a47d02e` (`tenant_id`, `owner_account_id`, `conversation_id`, `created_at`),
  KEY `idx_conversation_turn_d426023` (`tenant_id`, `owner_account_id`, `conversation_id`),
  UNIQUE KEY `uk_conversation_turn_27d1a74` (`tenant_id`, `owner_account_id`, `conversation_id`, `turn_no`),
  UNIQUE KEY `uk_conversation_turn_a4abead` (`tenant_id`, `owner_account_id`, `active_conversation_id`),
  KEY `idx_conversation_turn_29a7882` (`tenant_id`, `owner_account_id`, `conversation_id`, `run_id`),
  UNIQUE KEY `uk_conversation_turn_private_run` (`tenant_id`, `run_id`),
  CONSTRAINT `fk_conversation_conversation_turn_rel408` FOREIGN KEY (`tenant_id`, `owner_account_id`, `conversation_id`) REFERENCES `conversation_conversation` (`tenant_id`, `owner_account_id`, `conversation_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-091 sparkrise.conversation_conversation_message（私有对话消息）
--   私有对话消息的单一权威，任意客户/平台角色均不得越过唯一owner校验。
CREATE TABLE IF NOT EXISTS `conversation_conversation_message` (
  `message_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '消息不透明主键',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '租户边界，来自customer可信上下文',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '固定工作空间，必须仍有有效成员权限',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '固定素材库，不能把同租户视作对话共享',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '固定业务节点；切库/切节点新建对话',
  `owner_account_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '唯一可见用户account_id；创建时取会话身份，永久不可转让/自报',
  `conversation_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '父对话',
  `turn_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '父轮次，包含相同owner范围',
  `seq` BIGINT UNSIGNED NOT NULL COMMENT '本对话严格递增顺序，不等同流事件序号',
  `role` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '客户可见消息类别；没有system/tool/thought原文',
  `status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'user接受即complete；assistant按已提交批次推进',
  `content_text` MEDIUMTEXT NOT NULL COMMENT '纯文本/受限Markdown；服务层UTF-8字节/字符上限，不能用数据库容量充当请求预算',
  `content_hash` BINARY(32) NULL DEFAULT NULL COMMENT '已提交文本hash，redacted后置NULL不留原文hash匹配索引',
  `citations` JSON NOT NULL COMMENT 'JS-22已授权资源ID/版本/片段定位，无持久签名URL；每次展开重验',
  `redacted_at` DATETIME(6) NULL DEFAULT NULL COMMENT '删除清理正文时间；保留最小技术墓碑',
  `created_at` DATETIME(6) NOT NULL COMMENT 'UTC创建时间',
  `updated_at` DATETIME(6) NOT NULL COMMENT 'UTC更新时间',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '条件更新行版本，分配序号/状态更新均增加',
  PRIMARY KEY (`message_id`),
  UNIQUE KEY `uk_conversation_message_134ed8e` (`tenant_id`, `owner_account_id`, `conversation_id`, `message_id`),
  KEY `idx_conversation_message_a47d02e` (`tenant_id`, `owner_account_id`, `conversation_id`, `created_at`),
  KEY `idx_conversation_message_d426023` (`tenant_id`, `owner_account_id`, `conversation_id`),
  UNIQUE KEY `uk_conversation_message_78c8c50` (`tenant_id`, `owner_account_id`, `conversation_id`, `seq`),
  UNIQUE KEY `uk_conversation_message_ff7b760` (`tenant_id`, `owner_account_id`, `turn_id`, `role`),
  KEY `idx_conversation_message_02406b6` (`tenant_id`, `owner_account_id`, `conversation_id`, `turn_id`),
  CONSTRAINT `fk_conversation_conversation_message_rel409` FOREIGN KEY (`tenant_id`, `owner_account_id`, `conversation_id`) REFERENCES `conversation_conversation` (`tenant_id`, `owner_account_id`, `conversation_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_conversation_conversation_message_rel410` FOREIGN KEY (`tenant_id`, `owner_account_id`, `conversation_id`, `turn_id`) REFERENCES `conversation_conversation_turn` (`tenant_id`, `owner_account_id`, `conversation_id`, `turn_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-043 sparkrise.distribution_platform_account（外部平台账号）
--   外部账号身份、授权范围与Secret引用，不是登录账号。
CREATE TABLE IF NOT EXISTS `distribution_platform_account` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `pa_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '外部平台账号主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `platform` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '外部内容平台编码；具体允许值见本行枚举规则',
  `external_account_id` VARCHAR(191) NOT NULL COMMENT '外部平台账号标识；外部平台账号的业务字段',
  `auth_status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'unauthorized' COMMENT '授权状态；具体允许值见本行枚举规则',
  `auth_expire` DATETIME(6) NULL DEFAULT NULL COMMENT '授权到期时间；外部平台账号的业务字段',
  `sync_frequency` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'daily' COMMENT '同步频率；具体允许值见本行枚举规则',
  `sync_status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'normal' COMMENT '同步状态；具体允许值见本行枚举规则',
  `sync_time_of_day` TIME NOT NULL DEFAULT '08:00' COMMENT '账号原时区的每日同步时刻，结合timezone计算UTC；不是带日期的UTC时间戳',
  `rpa_enabled` TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否启用受控RPA；外部平台账号的业务字段',
  `timezone` VARCHAR(512) NOT NULL DEFAULT 'Asia/Shanghai' COMMENT '平台账号原始时区；外部平台账号的业务字段',
  `api_available` TINYINT(1) NOT NULL DEFAULT 1 COMMENT '是否具备平台API能力；外部平台账号的业务字段',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC精确到微秒；原时区另列保存',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `secret_ref` VARCHAR(255) NULL DEFAULT NULL COMMENT '凭据管理系统引用；外部平台账号的业务字段',
  `key_id` VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '加密或签名密钥版本；外部平台账号的业务字段',
  `scopes` JSON NOT NULL COMMENT '平台授权范围；外部平台账号的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `credential_version` BIGINT UNSIGNED NOT NULL COMMENT '凭据修订号；外部平台账号的业务字段',
  `revoked_at` DATETIME(6) NULL DEFAULT NULL COMMENT '撤销时间，UTC精确到微秒；原时区另列保存',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`pa_id`),
  UNIQUE KEY `uk_platform_account_d4bb735` (`tenant_id`, `pa_id`),
  KEY `idx_platform_account_43f1e42` (`tenant_id`, `library_id`, `created_at`, `pa_id`),
  UNIQUE KEY `uk_platform_account_755e754` (`tenant_id`, `library_id`, `pa_id`),
  UNIQUE KEY `uk_platform_account_c746eb6` (`tenant_id`, `library_id`, `platform`, `external_account_id`),
  KEY `idx_platform_account_922354d` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-094 sparkrise.distribution_credential_version（平台动态凭据密文版本）
--   动态OAuthToken加密持久化；静态DB/Redis/供应商API Key和加密根Key仍只读挂载，不把它们复制到本表或Nacos。
CREATE TABLE IF NOT EXISTS `distribution_credential_version` (
  `secret_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '密文版本主键，原刷新/重封装意图稳定派生',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，不由Token响应自报',
  `pa_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'distribution平台账号，必须同租户',
  `secret_ref` VARCHAR(255) NOT NULL COMMENT 'cred://distribution/<secret_version_id>；不是URL或明文Token',
  `key_id` VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '只读挂载加密Key版本ID，未来可映射密钥服务版本',
  `cipher_algorithm` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'AES-256-GCM' COMMENT '固定成熟AEAD算法，不接受用户算法/实现',
  `nonce` BINARY(12) NOT NULL COMMENT '每次加密重新生成96bit nonce，禁止同key重用',
  `ciphertext` LONGBLOB NOT NULL COMMENT '加密后的access/refresh Token及必要供应商字段，包含认证tag',
  `aad_hash` BINARY(32) NOT NULL COMMENT 'AAD绑定env/module/tenant/pa/version/ref/schema/key_id，实际AAD可由字段和固定环境重建',
  `payload_schema` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'platform-token.v1' COMMENT '明文结构注册版本，解密仅必要内存中使用',
  `access_expires_at` DATETIME(6) NULL DEFAULT NULL COMMENT '真实access token到期；未知时adapter按安全规则禁新使用',
  `refresh_expires_at` DATETIME(6) NULL DEFAULT NULL COMMENT '真实refresh到期或供应商明确无此值',
  `retention_until` DATETIME(6) NOT NULL COMMENT '最小凭据保留窗口，仍被账号/在途/恢复引用时禁止物理删除',
  `status` VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'staged' COMMENT '密文已保存/指针提交/已撤销；committed不表示仍是当前指针',
  `refresh_operation_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '一次刷新或本地重封装的稳定意图；重复查原密文，不重发Token请求',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '状态CAS版本；nonce/ciphertext/AAD等内容封存后不可改',
  `created_at` DATETIME(6) NOT NULL COMMENT '密文版本首次持久化时间',
  `revoked_at` DATETIME(6) NULL DEFAULT NULL COMMENT '仅撤销标记时间，不抹原刷新事实',
  PRIMARY KEY (`secret_version_id`),
  UNIQUE KEY `uk_credential_scope` (`tenant_id`, `secret_version_id`),
  UNIQUE KEY `uk_credential_ref` (`secret_ref`),
  UNIQUE KEY `uk_credential_nonce` (`key_id`, `nonce`),
  UNIQUE KEY `uk_credential_refresh` (`tenant_id`, `pa_id`, `refresh_operation_id`),
  KEY `idx_credential_retention` (`status`, `retention_until`, `secret_version_id`),
  CONSTRAINT `fk_distribution_credential_version_rel431` FOREIGN KEY (`tenant_id`, `pa_id`) REFERENCES `distribution_platform_account` (`tenant_id`, `pa_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-045 sparkrise.distribution_publish_task（单平台发布任务）
--   确认作品/文案、排期和独立发布run。
CREATE TABLE IF NOT EXISTS `distribution_publish_task` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `publish_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '单平台发布任务主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `content_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '规划域日历内容条目标识，不是成片ID；跨服务时为逻辑引用',
  `batch_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '平台发布批次标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `platform` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '外部内容平台编码；具体允许值见本行枚举规则',
  `external_account_id` VARCHAR(191) NOT NULL COMMENT '外部平台账号标识；单平台发布任务的业务字段',
  `title` VARCHAR(255) NULL DEFAULT '' COMMENT '标题；单平台发布任务的业务字段',
  `tags` JSON NOT NULL COMMENT '手工标签；单平台发布任务的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `description` LONGTEXT NULL COMMENT '说明；单平台发布任务的业务字段',
  `cover_key` VARCHAR(1024) NULL DEFAULT '' COMMENT '封面稳定对象键投影；单平台发布任务的业务字段',
  `ratio` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT '' COMMENT '画面宽高比；具体允许值见本行枚举规则',
  `schedule_time` DATETIME(6) NULL DEFAULT NULL COMMENT '标准化UTC发布时间；单平台发布任务的业务字段',
  `schedule_tz` VARCHAR(512) NOT NULL DEFAULT 'Asia/Shanghai' COMMENT '用户原始排期时区；单平台发布任务的业务字段',
  `status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'queued' COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `error_code` VARCHAR(512) NULL DEFAULT '' COMMENT '标准错误码；单平台发布任务的业务字段',
  `rpa_risk` BIGINT NOT NULL DEFAULT 0 COMMENT 'RPA风险标记；单平台发布任务的业务字段',
  `published_url` VARCHAR(1024) NULL DEFAULT '' COMMENT '平台公开作品地址；单平台发布任务的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC精确到微秒；原时区另列保存',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `platform_account_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '平台授权账号资源标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `workflow_run_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `last_run_version` BIGINT UNSIGNED NOT NULL COMMENT '已同步的运行状态版本；单平台发布任务的业务字段',
  `artifact_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '最终产物标识；参见本表关系/跨域引用约束',
  `artifact_revision` BIGINT UNSIGNED NOT NULL COMMENT '被冻结的资产产物版本，发布不得自动改用较新版本',
  `script_revision_ref` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '规划域不可变脚本修订标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `source_snapshot` JSON NOT NULL COMMENT '固定的输入来源快照；单平台发布任务的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `publish_command_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '发布命令标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `external_publish_id` VARCHAR(191) NULL DEFAULT NULL COMMENT '平台外部发布标识；单平台发布任务的业务字段',
  `outcome_state` VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '外部副作用对账状态；具体允许值见本行枚举规则',
  `approved_by` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '批准该高风险操作的登录账号ID，须核验权限与输入版本',
  `approval_input_hash` BINARY(32) NULL DEFAULT NULL COMMENT 'SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  `scope_snapshot` JSON NOT NULL COMMENT 'JS-17：接受时固定node/祖先ID路径、语义profile版本/hash、schema版本、tree/authz版本和来源；不被当前树改写',
  PRIMARY KEY (`publish_id`),
  UNIQUE KEY `uk_publish_task_a1fb000` (`tenant_id`, `publish_id`),
  KEY `idx_publish_task_7549510` (`tenant_id`, `library_id`, `created_at`, `publish_id`),
  KEY `idx_publish_task_943e5c0` (`tenant_id`, `library_id`, `platform_account_id`),
  KEY `idx_publish_task_9acb10f` (`tenant_id`, `workflow_run_id`),
  UNIQUE KEY `uk_publish_task_d8907bd` (`tenant_id`, `publish_command_id`),
  KEY `idx_publish_task_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_distribution_publish_task_rel229` FOREIGN KEY (`tenant_id`, `library_id`, `platform_account_id`) REFERENCES `distribution_platform_account` (`tenant_id`, `library_id`, `pa_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-044 sparkrise.distribution_publish_receipt（平台回执）
--   验签/去重后的外部事件与发布结果证据。
CREATE TABLE IF NOT EXISTS `distribution_publish_receipt` (
  `receipt_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '平台回执主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `publish_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '已关联发布任务；可信但无法匹配时NULL并留orphaned，tenant从平台账号得出',
  `platform` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '外部内容平台编码；平台回执的业务字段',
  `provider_account_ref` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '分发域platform_account.pa_id；不是sparkrise.ai_provider_account。由验证后的平台连接配置映射',
  `provider_event_id` VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '供应商事件标识；平台回执的业务字段',
  `external_publish_id` VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '平台外部发布标识；平台回执的业务字段',
  `receipt_state` VARCHAR(24) NOT NULL COMMENT '已验证回执状态；具体允许值见本行枚举规则',
  `signature_verified` TINYINT(1) NOT NULL COMMENT '是否通过验签；平台回执的业务字段',
  `payload_hash` BINARY(32) NOT NULL COMMENT '规范载荷SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `evidence_ref` VARCHAR(1024) NULL DEFAULT NULL COMMENT '不可变审核/回执证据的受控对象引用，不是永久下载URL',
  `provider_occurred_at` DATETIME(6) NULL DEFAULT NULL COMMENT '供应商事件发生时间，UTC精确到微秒；原时区另列保存',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `verification_method` VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '可信来源验证方式：signature或authenticated_poll；不能将未验签回调伪装为轮询',
  `verified` TINYINT(1) NOT NULL COMMENT '可信来源已验证标志，0/1；signature方式要求signature_verified=1，轮询必须来自已认证平台适配器',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`receipt_id`),
  UNIQUE KEY `uk_publish_receipt_fee1950` (`tenant_id`, `receipt_id`),
  KEY `idx_publish_receipt_4cfccd2` (`tenant_id`, `library_id`, `created_at`, `receipt_id`),
  UNIQUE KEY `uk_publish_receipt_4d12dfc` (`platform`, `provider_account_ref`, `provider_event_id`),
  KEY `idx_publish_receipt_3dc543a` (`tenant_id`, `publish_id`, `created_at`),
  KEY `idx_publish_receipt_a1fb000` (`tenant_id`, `publish_id`),
  KEY `idx_publish_receipt_34c0c6f` (`tenant_id`, `provider_account_ref`),
  KEY `idx_publish_receipt_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_distribution_publish_receipt_rel232` FOREIGN KEY (`tenant_id`, `publish_id`) REFERENCES `distribution_publish_task` (`tenant_id`, `publish_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_distribution_publish_receipt_rel233` FOREIGN KEY (`tenant_id`, `provider_account_ref`) REFERENCES `distribution_platform_account` (`tenant_id`, `pa_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-046 sparkrise.insight_data_import（指标文件导入）
--   来源文件/批次/hash/schema/处理统计。
CREATE TABLE IF NOT EXISTS `insight_data_import` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `import_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '指标文件导入主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `file_key` VARCHAR(1024) NOT NULL COMMENT '稳定对象键投影；指标文件导入的业务字段',
  `format` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '文件格式；具体允许值见本行枚举规则',
  `status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'parsing' COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `row_count` BIGINT NOT NULL DEFAULT 0 COMMENT '文件行数；指标文件导入的业务字段',
  `error_msg` VARCHAR(512) NULL DEFAULT '' COMMENT '脱敏错误摘要；指标文件导入的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `object_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '对象存储清单标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `import_hash` BINARY(32) NOT NULL COMMENT 'SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `schema_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '协议schema版本；指标文件导入的业务字段',
  `source_platform` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '来源平台；指标文件导入的业务字段',
  `source_account_ref` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '来源平台账号资源标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `caliber_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '指标口径版本；指标文件导入的业务字段',
  `command_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `workflow_run_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `last_run_version` BIGINT UNSIGNED NOT NULL COMMENT '已同步的运行状态版本；指标文件导入的业务字段',
  `success_rows` BIGINT UNSIGNED NOT NULL COMMENT '成功处理行数；指标文件导入的业务字段',
  `error_rows` BIGINT UNSIGNED NOT NULL COMMENT '错误行数；指标文件导入的业务字段',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`import_id`),
  UNIQUE KEY `uk_data_import_6aa88ea` (`tenant_id`, `import_id`),
  KEY `idx_data_import_b571800` (`tenant_id`, `library_id`, `created_at`, `import_id`),
  KEY `idx_data_import_9acb10f` (`tenant_id`, `workflow_run_id`),
  UNIQUE KEY `uk_data_import_edcad8c` (`tenant_id`, `command_id`),
  KEY `idx_data_import_ffb4d8f` (`tenant_id`, `library_id`, `import_hash`),
  KEY `idx_data_import_922354d` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-047 sparkrise.insight_event（客户产品埋点）
--   脱敏的用户行为事件与来源去重标识。
CREATE TABLE IF NOT EXISTS `insight_event` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `event_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '客户产品埋点主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `account_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '登录账号标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `event_type` VARCHAR(512) NOT NULL COMMENT '事件类型；具体允许值见本行枚举规则',
  `payload` JSON NOT NULL COMMENT '版本化事件载荷；客户产品埋点的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `schema_version` INT UNSIGNED NOT NULL COMMENT '协议schema版本；客户产品埋点的业务字段',
  `session_hash` BINARY(32) NULL DEFAULT NULL COMMENT '会话伪名化HMAC-SHA256结果，密钥只在Secret管理并按策略轮换；不是匿名化保证，仍执行隐私保留/访问控制',
  `occurred_at` DATETIME(6) NOT NULL COMMENT '业务事件发生时间，UTC精确到微秒；原时区另列保存',
  `source_event_id` VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '来源侧事件标识；客户产品埋点的业务字段',
  `payload_hash` BINARY(32) NOT NULL COMMENT '规范载荷SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`event_id`),
  UNIQUE KEY `uk_event_e60d2ad` (`tenant_id`, `event_id`),
  KEY `idx_event_6105863` (`tenant_id`, `library_id`, `created_at`, `event_id`),
  UNIQUE KEY `uk_event_44069e8` (`tenant_id`, `source_event_id`),
  KEY `idx_event_922354d` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-048 sparkrise.insight_import_row_error（导入行错误）
--   行列级安全错误摘要与原行hash。
CREATE TABLE IF NOT EXISTS `insight_import_row_error` (
  `row_error_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '导入行错误主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `import_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '指标导入批次data_import标识',
  `row_no` BIGINT UNSIGNED NOT NULL COMMENT '来源文件行号；导入行错误的业务字段',
  `column_name` VARCHAR(128) NOT NULL DEFAULT '*' COMMENT '错误列名或整行标记；导入行错误的业务字段',
  `error_code` VARCHAR(64) NOT NULL COMMENT '标准错误码；导入行错误的业务字段',
  `safe_detail` VARCHAR(1024) NOT NULL COMMENT '脱敏错误说明；导入行错误的业务字段',
  `source_row_hash` BINARY(32) NOT NULL COMMENT 'SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `status` VARCHAR(16) NOT NULL COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`row_error_id`),
  UNIQUE KEY `uk_import_row_error_01a7e21` (`tenant_id`, `row_error_id`),
  KEY `idx_import_row_error_547c6da` (`tenant_id`, `library_id`, `created_at`, `row_error_id`),
  UNIQUE KEY `uk_import_row_error_207f804` (`tenant_id`, `import_id`, `row_no`, `column_name`, `error_code`),
  KEY `idx_import_row_error_f0a54be` (`import_id`, `status`),
  KEY `idx_import_row_error_6aa88ea` (`tenant_id`, `import_id`),
  KEY `idx_import_row_error_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_insight_import_row_error_rel237` FOREIGN KEY (`tenant_id`, `import_id`) REFERENCES `insight_data_import` (`tenant_id`, `import_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-050 sparkrise.insight_metric_observation（指标观测明细）
--   按平台/账号/内容/窗口/来源/口径区分的原始计数。
CREATE TABLE IF NOT EXISTS `insight_metric_observation` (
  `observation_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '指标观测明细主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `content_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '规划域日历内容条目标识，不是成片ID；跨服务时为逻辑引用',
  `platform` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '外部内容平台编码；指标观测明细的业务字段',
  `platform_account_ref` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '分发域平台授权账号资源标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `data_source` VARCHAR(24) NOT NULL COMMENT '自然或广告数据来源；指标观测明细的业务字段',
  `metric_date` DATE NOT NULL COMMENT '指标所属统计日期；指标观测明细的业务字段',
  `window_start` DATETIME(6) NOT NULL COMMENT '统计窗口起点；指标观测明细的业务字段',
  `window_end` DATETIME(6) NOT NULL COMMENT '统计窗口终点；指标观测明细的业务字段',
  `caliber_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '指标口径版本；指标观测明细的业务字段',
  `source_batch_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'source_batch_type=import时对应data_import.import_id，sync时对应sync_task.sync_id；两者均为insight本域对象',
  `counts` JSON NOT NULL COMMENT '白名单原始计数；指标观测明细的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `spend` DECIMAL(18,6) NULL DEFAULT NULL COMMENT '广告花费；指标观测明细的业务字段；精确十进制金额，币种由currency或pricing_currency说明',
  `revenue` DECIMAL(18,6) NULL DEFAULT NULL COMMENT '可归因收入；指标观测明细的业务字段；精确十进制金额，币种由currency或pricing_currency说明',
  `currency` CHAR(3) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'ISO币种编码；指标观测明细的业务字段',
  `source_row_hash` BINARY(32) NOT NULL COMMENT 'SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `public_metrics` JSON NOT NULL COMMENT '经授权脱敏的指标扩展；指标观测明细的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `source_batch_type` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '来源批次类别import/sync，决定source_batch_id引用哪张表',
  `legacy_metric_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '旧metric.metric_id兼容映射；新观测可为空，查询接口按映射返回稳定ID；预留导入映射，新站不填也不作为授权或业务主键',
  `observed_at` DATETIME(6) NOT NULL COMMENT '本次来源采集/同步确认的UTC时刻，区别于统计窗口和业务入库created_at',
  `caliber_snapshot` JSON NOT NULL COMMENT '指标来源口径快照：快照/增量、窗口、平台时区、计数单位和币种规则，不能只存一个无法解释的版本标签',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  `scope_snapshot` JSON NOT NULL COMMENT 'JS-17：接受时固定node/祖先ID路径、语义profile版本/hash、schema版本、tree/authz版本和来源；不被当前树改写',
  PRIMARY KEY (`observation_id`),
  UNIQUE KEY `uk_metric_observation_0b921a5` (`tenant_id`, `observation_id`),
  KEY `idx_metric_observation_5eacc9c` (`tenant_id`, `library_id`, `created_at`, `observation_id`),
  UNIQUE KEY `uk_metric_observation_a61ca6e` (`tenant_id`, `platform`, `platform_account_ref`, `content_id`, `metric_date`, `window_start`, `window_end`, `data_source`, `caliber_version`),
  KEY `idx_metric_observation_19df2ad` (`tenant_id`, `library_id`, `metric_date`),
  UNIQUE KEY `uk_metric_observation_legacy` (`tenant_id`, `legacy_metric_id`),
  KEY `idx_metric_observation_922354d` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-051 sparkrise.insight_report（分析报告）
--   确定性指标证据、快照与AI解释版本。
CREATE TABLE IF NOT EXISTS `insight_report` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `report_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '分析报告主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `report_type` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '报告类型；具体允许值见本行枚举规则',
  `target_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '带target_type的目标业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `conclusion` LONGTEXT NULL COMMENT '分析结论；分析报告的业务字段',
  `evidence` JSON NOT NULL COMMENT '分析证据结构；分析报告的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `detail` JSON NOT NULL COMMENT '结构化详情；分析报告的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `model_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `model_snapshot` JSON NOT NULL COMMENT '使用时模型能力快照；分析报告的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `data_snapshot` JSON NOT NULL COMMENT '分析时固定数据快照；分析报告的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `data_hash` BINARY(32) NOT NULL COMMENT 'SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `prompt_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '提示词版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `workflow_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '工作流定义版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `result_schema_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '报告结果schema版本；分析报告的业务字段',
  `evidence_status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '证据充足性；具体允许值见本行枚举规则',
  `workflow_run_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `last_run_version` BIGINT UNSIGNED NOT NULL COMMENT '已同步的运行状态版本；分析报告的业务字段',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`report_id`),
  UNIQUE KEY `uk_report_0d3b94f` (`tenant_id`, `report_id`),
  KEY `idx_report_b8e5e4e` (`tenant_id`, `library_id`, `created_at`, `report_id`),
  KEY `idx_report_9acb10f` (`tenant_id`, `workflow_run_id`),
  KEY `idx_report_922354d` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-049 sparkrise.insight_iteration_suggestion（迭代建议）
--   报告修订生成的建议和跨域采纳命令。
CREATE TABLE IF NOT EXISTS `insight_iteration_suggestion` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `suggestion_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '迭代建议主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `report_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '分析报告标识；参见本表关系/跨域引用约束',
  `feature_json` JSON NOT NULL COMMENT '提取的内容特征；迭代建议的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `suggestion` LONGTEXT NOT NULL COMMENT '建议正文；迭代建议的业务字段',
  `applied` TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否已采纳的受控查询投影；迭代建议的业务字段',
  `applied_at` DATETIME(6) NULL DEFAULT NULL COMMENT '建议采纳时间，UTC精确到微秒；原时区另列保存',
  `applied_plan_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '已采纳到的规划域plan_id，跨服务逻辑引用',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `source_report_revision` BIGINT UNSIGNED NOT NULL COMMENT '来源报告修订号；迭代建议的业务字段',
  `strategy_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '生成建议的策略版本；迭代建议的业务字段',
  `apply_command_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '建议采纳命令标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `target_plan_revision` BIGINT UNSIGNED NULL DEFAULT NULL COMMENT '采纳目标规划版本；迭代建议的业务字段',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`suggestion_id`),
  UNIQUE KEY `uk_iteration_suggestion_ded10ae` (`tenant_id`, `suggestion_id`),
  KEY `idx_iteration_suggestion_a7479ef` (`tenant_id`, `library_id`, `created_at`, `suggestion_id`),
  KEY `idx_iteration_suggestion_0d3b94f` (`tenant_id`, `report_id`),
  KEY `idx_iteration_suggestion_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_insight_iteration_suggestion_rel238` FOREIGN KEY (`tenant_id`, `report_id`) REFERENCES `insight_report` (`tenant_id`, `report_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-052 sparkrise.insight_sync_task（指标同步任务）
--   平台账号/窗口/游标和本域run投影。
CREATE TABLE IF NOT EXISTS `insight_sync_task` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `sync_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '指标同步任务主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `platform` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '外部内容平台编码；指标同步任务的业务字段',
  `sync_type` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '同步来源类别；具体允许值见本行枚举规则',
  `status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'running' COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `attempts` BIGINT NOT NULL DEFAULT 0 COMMENT '投递或处理尝试次数；指标同步任务的业务字段',
  `error_code` VARCHAR(512) NULL DEFAULT '' COMMENT '标准错误码；指标同步任务的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC精确到微秒；原时区另列保存',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `workflow_run_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `last_run_version` BIGINT UNSIGNED NOT NULL COMMENT '已同步的运行状态版本；指标同步任务的业务字段',
  `platform_account_ref` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '分发域平台授权账号资源标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `cursor_ref` VARCHAR(1024) NULL DEFAULT NULL COMMENT '同步游标的受控引用；指标同步任务的业务字段',
  `window_start` DATETIME(6) NOT NULL COMMENT '统计窗口起点；指标同步任务的业务字段',
  `window_end` DATETIME(6) NOT NULL COMMENT '统计窗口终点；指标同步任务的业务字段',
  `command_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`sync_id`),
  UNIQUE KEY `uk_sync_task_86f769b` (`tenant_id`, `sync_id`),
  KEY `idx_sync_task_ea456ad` (`tenant_id`, `library_id`, `created_at`, `sync_id`),
  KEY `idx_sync_task_9acb10f` (`tenant_id`, `workflow_run_id`),
  UNIQUE KEY `uk_sync_task_edcad8c` (`tenant_id`, `command_id`),
  KEY `idx_sync_task_922354d` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-053 sparkrise.viral_viral（爆款素材与分析）
--   受控链接/文件/文本输入及结构拆解任务。
CREATE TABLE IF NOT EXISTS `viral_viral` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `viral_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '爆款素材与分析主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `source_url` VARCHAR(1024) NULL DEFAULT '' COMMENT '受控外部来源地址；爆款素材与分析的业务字段',
  `import_type` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '输入形式；具体允许值见本行枚举规则',
  `source_key` VARCHAR(1024) NULL DEFAULT '' COMMENT '输入对象键；爆款素材与分析的业务字段',
  `source_text` LONGTEXT NULL COMMENT '来源文本；爆款素材与分析的业务字段',
  `source_text_type` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '输入文本类型（字幕/描述/手填/脚本文案）；仅说明来源类别，不等于已核实逐字字幕',
  `structure_json` JSON NOT NULL COMMENT '结构拆解结果；爆款素材与分析的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `hooks` JSON NOT NULL COMMENT '爆点与钩子列表；爆款素材与分析的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `adapted_script` LONGTEXT NULL COMMENT '仿写脚本；爆款素材与分析的业务字段',
  `status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'imported' COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `degrades` JSON NOT NULL COMMENT '降级原因列表；爆款素材与分析的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `compliance_confirmed` TINYINT(1) NOT NULL DEFAULT 0 COMMENT '用户是否声明合规；爆款素材与分析的业务字段',
  `infringement_risk` TINYINT(1) NOT NULL DEFAULT 0 COMMENT '版权风险提示；爆款素材与分析的业务字段',
  `error_code` VARCHAR(512) NULL DEFAULT '' COMMENT '标准错误码；爆款素材与分析的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC精确到微秒；原时区另列保存',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `source_revision` BIGINT UNSIGNED NOT NULL COMMENT '来源业务修订号；爆款素材与分析的业务字段',
  `source_hash` BINARY(32) NOT NULL COMMENT '来源原始内容指纹；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `rights_declaration` JSON NOT NULL COMMENT '来源权利声明快照；爆款素材与分析的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `workflow_run_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `last_run_version` BIGINT UNSIGNED NOT NULL COMMENT '已同步的运行状态版本；爆款素材与分析的业务字段',
  `source_object_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '来源对象清单标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `source_evidence_ref` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '逻辑引用 insight_market_evidence.evidence_id（经许可的公开市场证据来源）；跨模块逻辑引用，无跨模块FK',
  `current_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '当前有效版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `deleted_at` DATETIME(6) NULL DEFAULT NULL COMMENT '软删除时间，UTC精确到微秒；原时区另列保存',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`viral_id`),
  UNIQUE KEY `uk_viral_a95481d` (`tenant_id`, `viral_id`),
  KEY `idx_viral_a00da0b` (`tenant_id`, `library_id`, `created_at`, `viral_id`),
  UNIQUE KEY `uk_viral_9ea492c` (`tenant_id`, `library_id`, `viral_id`),
  KEY `idx_viral_5bc2e24` (`tenant_id`, `viral_id`, `current_version_id`),
  KEY `idx_viral_9acb10f` (`tenant_id`, `workflow_run_id`),
  KEY `idx_viral_922354d` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-054 sparkrise.viral_viral_version（仿写脚本版本）
--   固定模型/提示词/来源快照的仿写和确认版本。
CREATE TABLE IF NOT EXISTS `viral_viral_version` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '仿写脚本版本主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `viral_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '爆款素材与分析标识；参见本表关系/跨域引用约束',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `version_no` BIGINT UNSIGNED NOT NULL COMMENT '业务版本序号；仿写脚本版本的业务字段',
  `adapted_script` LONGTEXT NOT NULL COMMENT '仿写脚本；仿写脚本版本的业务字段',
  `write_style` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'real_life' COMMENT '仿写风格；具体允许值见本行枚举规则',
  `target_platform` VARCHAR(512) NOT NULL DEFAULT 'douyin' COMMENT '仿写目标平台；仿写脚本版本的业务字段',
  `knowledge_ids` JSON NOT NULL COMMENT '知识来源ID兼容列表；仿写脚本版本的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `producible` TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否满足进入生产的条件；仿写脚本版本的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `model_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `model_snapshot` JSON NOT NULL COMMENT '使用时模型能力快照；仿写脚本版本的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `prompt_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '提示词版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `workflow_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '工作流定义版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `input_hash` BINARY(32) NOT NULL COMMENT '规范输入SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `source_snapshot` JSON NOT NULL COMMENT '固定的输入来源快照；仿写脚本版本的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `confirmed_by` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '确认人账号标识；仿写脚本版本的业务字段',
  `confirmed_at` DATETIME(6) NULL DEFAULT NULL COMMENT '人工确认时间；仿写脚本版本的业务字段',
  `status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`version_id`),
  UNIQUE KEY `uk_viral_version_0308b1d` (`tenant_id`, `version_id`),
  KEY `idx_viral_version_0766b87` (`tenant_id`, `library_id`, `created_at`, `version_id`),
  KEY `idx_viral_version_9ea492c` (`tenant_id`, `library_id`, `viral_id`),
  UNIQUE KEY `uk_viral_version_e8b3318` (`tenant_id`, `viral_id`, `version_id`),
  UNIQUE KEY `uk_viral_version_eb736ca` (`tenant_id`, `viral_id`, `version_no`),
  KEY `idx_viral_version_922354d` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-055 sparkrise.viral_viral_video（仿写到生产映射）
--   一份仿写修订到生产任务的幂等交接。
CREATE TABLE IF NOT EXISTS `viral_viral_video` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `vv_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '仿写到生产映射主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `viral_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '爆款素材与分析标识；参见本表关系/跨域引用约束',
  `version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '本表版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `task_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '生产域generate_task业务标识，不是队列ID或workflow_run_id',
  `status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'running' COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `error_code` VARCHAR(512) NULL DEFAULT '' COMMENT '标准错误码；仿写到生产映射的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `handoff_command_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '仿写转生产命令标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `source_revision` BIGINT UNSIGNED NOT NULL COMMENT '来源业务修订号；仿写到生产映射的业务字段',
  `production_run_ref` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '生产域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `last_event_revision` BIGINT UNSIGNED NOT NULL COMMENT '已应用的外域事件版本；仿写到生产映射的业务字段',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`vv_id`),
  UNIQUE KEY `uk_viral_video_322283f` (`tenant_id`, `vv_id`),
  KEY `idx_viral_video_73964c9` (`tenant_id`, `library_id`, `created_at`, `vv_id`),
  KEY `idx_viral_video_e8b3318` (`tenant_id`, `viral_id`, `version_id`),
  UNIQUE KEY `uk_viral_video_905c237` (`tenant_id`, `handoff_command_id`),
  KEY `idx_viral_video_922354d` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ============================================================
-- CHG-013 市场数据（W0 DBT-095~098，定义已写入 26；DDL 待评审批准后执行）
-- 设计：仅 insight 模块私有表；跨模块只逻辑引用（无跨模块物理 FK）。
-- ============================================================

CREATE TABLE IF NOT EXISTS `insight_market_query` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID',
  `query_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '市场查询主键；由应用生成稳定不透明ID',
  `command_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '幂等业务命令标识（入口Idempotency-Key绑定）',
  `actor_account_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '发起查询的本人账号',
  `purpose` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '查询用途：discovery, benchmark, assistant',
  `platform` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '外部内容平台编码；首期仅douyin',
  `provider` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '市场数据供应商编码；由服务端路由选定',
  `capability` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '市场能力编码',
  `kind` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'content_search' COMMENT '查询种类：content_search, content_detail, benchmark_cohort',
  `request_hash` BINARY(32) NOT NULL COMMENT '规范化请求参数SHA256',
  `params_snapshot` JSON NOT NULL COMMENT '规范化请求参数快照（不含密钥/URL）',
  `provider_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT '' COMMENT '路由选定的供应商适配器版本',
  `session_ref` VARCHAR(255) NULL DEFAULT NULL COMMENT '供应商会话的受控加密或哈希引用，不存session_id原值',
  `cursor_ref` VARCHAR(1024) NULL DEFAULT NULL COMMENT '下一页游标的受控引用',
  `status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'accepted' COMMENT 'accepted, running, succeeded, partial, failed, unknown, awaiting_confirmation, expired',
  `attempt` BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '已派发出站尝试序号',
  `quote_ref` JSON NOT NULL COMMENT '报价与确认快照（quote版本、预估积分、bill_to、confirmed）',
  `budget_ref` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '预占的硬预算行标识（同模块引用insight_market_budget.budget_id）',
  `result_items` JSON NULL DEFAULT NULL COMMENT '市场内容安全投影（MarketContent 列表）',
  `result_warnings` JSON NULL DEFAULT NULL COMMENT '安全警告（WarningCode 枚举）',
  `session_summary` JSON NULL DEFAULT NULL COMMENT '供应商 session 提醒摘要（不含 session_id）',
  `cost_summary` JSON NULL DEFAULT NULL COMMENT '成本摘要（estimated/settled/unknown/frozen）',
  `as_of` DATETIME(6) NULL DEFAULT NULL COMMENT '结果数据截至时间',
  `expires_at` DATETIME(6) NULL DEFAULT NULL COMMENT '结果/游标可读截止，UTC',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增',
  PRIMARY KEY (`query_id`),
  UNIQUE KEY `uk_market_query` (`tenant_id`, `query_id`),
  UNIQUE KEY `uk_market_query_command` (`tenant_id`, `command_id`),
  KEY `idx_market_query_budget` (`tenant_id`, `budget_ref`),
  KEY `idx_market_query_fingerprint` (`tenant_id`, `actor_account_id`, `purpose`, `platform`, `request_hash`),
  KEY `idx_market_query_scope` (`tenant_id`, `library_id`, `created_at`, `query_id`),
  KEY `idx_market_query_node` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `insight_market_call` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '业务节点ID',
  `call_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '市场供应商出站调用主键',
  `query_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属市场查询（同模块引用 insight_market_query）',
  `attempt` BIGINT UNSIGNED NOT NULL COMMENT '出站尝试序号',
  `endpoint` VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '供应商端点/能力名',
  `request_digest` BINARY(32) NOT NULL COMMENT '请求参数规范摘要 SHA256',
  `sent_at` DATETIME(6) NULL DEFAULT NULL COMMENT '发出时间，UTC',
  `receipt_digest` BINARY(32) NULL DEFAULT NULL COMMENT '脱敏回执摘要 SHA256',
  `response_sha256` BINARY(32) NULL DEFAULT NULL COMMENT '响应体 SHA256（不存原响应）',
  `classification` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'unknown' COMMENT 'ok/no_result_confirmed/param_error/permission/timeout/rate_limit/credits_exhausted/malformed/unknown',
  `cost_credits` DECIMAL(18,6) NULL DEFAULT NULL COMMENT '本次调用供应商积分（十进制）',
  `cost_status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'unknown' COMMENT 'estimated/settled/unknown/frozen/released',
  `reconcile_state` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'pending' COMMENT 'planned/sent/pending/done',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号',
  PRIMARY KEY (`call_id`),
  UNIQUE KEY `uk_market_call` (`tenant_id`, `call_id`),
  UNIQUE KEY `uk_market_call_query_attempt` (`tenant_id`, `query_id`, `attempt`),
  KEY `idx_market_call_query` (`tenant_id`, `query_id`),
  CONSTRAINT `fk_insight_market_call_rel444` FOREIGN KEY (`tenant_id`, `query_id`) REFERENCES `insight_market_query` (`tenant_id`, `query_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `insight_market_evidence` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '业务节点ID',
  `evidence_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '市场证据主键',
  `query_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属市场查询',
  `call_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '来源调用',
  `platform` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '平台编码',
  `provider` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '供应商编码',
  `content_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '平台稳定作品 ID（字符串）',
  `content_type` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'video' COMMENT '内容类型',
  `metrics` JSON NOT NULL COMMENT 'MarketMetrics 白名单投影',
  `observed_at` DATETIME(6) NOT NULL COMMENT '观测时间，UTC',
  `window_start` DATETIME(6) NOT NULL COMMENT '统计窗口起点，UTC',
  `window_end` DATETIME(6) NOT NULL COMMENT '统计窗口终点，UTC',
  `caliber_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '指标口径版本',
  `provider_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT '' COMMENT '供应商适配器版本',
  `license_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT '' COMMENT '许可版本',
  `expires_at` DATETIME(6) NULL DEFAULT NULL COMMENT '证据有效期截止，UTC',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号',
  PRIMARY KEY (`evidence_id`),
  UNIQUE KEY `uk_market_evidence` (`tenant_id`, `evidence_id`),
  UNIQUE KEY `uk_market_evidence_dedup` (`tenant_id`, `platform`, `provider`, `content_id`, `window_start`, `window_end`, `caliber_version`, `observed_at`),
  KEY `idx_market_evidence_query` (`tenant_id`, `query_id`),
  KEY `idx_market_evidence_scope` (`tenant_id`, `library_id`, `created_at`, `evidence_id`),
  KEY `idx_market_evidence_call` (`tenant_id`, `call_id`),
  CONSTRAINT `fk_insight_market_evidence_rel449` FOREIGN KEY (`tenant_id`, `query_id`) REFERENCES `insight_market_query` (`tenant_id`, `query_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_insight_market_evidence_rel450` FOREIGN KEY (`tenant_id`, `call_id`) REFERENCES `insight_market_call` (`tenant_id`, `call_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `insight_market_budget` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户',
  `budget_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '市场硬预算行主键',
  `purpose` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '查询用途',
  `window_date` DATE NOT NULL COMMENT '预算窗口日（UTC 自然日）',
  `limit_credits` DECIMAL(18,6) NOT NULL DEFAULT 0 COMMENT '当日硬预算（供应商积分）',
  `reserved_credits` DECIMAL(18,6) NOT NULL DEFAULT 0 COMMENT '已预占未结算',
  `used_credits` DECIMAL(18,6) NOT NULL DEFAULT 0 COMMENT '已结算已用',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号',
  PRIMARY KEY (`budget_id`),
  UNIQUE KEY `uk_market_budget` (`tenant_id`, `purpose`, `window_date`),
  UNIQUE KEY `uk_market_budget_tenant_id` (`tenant_id`, `budget_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

ALTER TABLE `insight_market_query` ADD CONSTRAINT `fk_insight_market_query_rel439` FOREIGN KEY (`tenant_id`, `budget_ref`) REFERENCES `insight_market_budget` (`tenant_id`, `budget_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;

-- ============================================================
-- 后置外键（打破循环依赖）
--
-- 以下表之间存在循环引用，MySQL 无法在 CREATE TABLE 内声明这些 FK，
-- 因此改为建表完成后再 ALTER TABLE 添加。约束语义完全相同
-- （同样 ON DELETE RESTRICT ON UPDATE RESTRICT）。
-- ============================================================

ALTER TABLE `viral_viral_version` ADD CONSTRAINT `fk_viral_viral_version_rel241` FOREIGN KEY (`tenant_id`, `library_id`, `viral_id`) REFERENCES `viral_viral` (`tenant_id`, `library_id`, `viral_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;
ALTER TABLE `viral_viral` ADD CONSTRAINT `fk_viral_viral_rel242` FOREIGN KEY (`tenant_id`, `viral_id`, `current_version_id`) REFERENCES `viral_viral_version` (`tenant_id`, `viral_id`, `version_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;
ALTER TABLE `viral_viral_video` ADD CONSTRAINT `fk_viral_viral_video_rel243` FOREIGN KEY (`tenant_id`, `viral_id`, `version_id`) REFERENCES `viral_viral_version` (`tenant_id`, `viral_id`, `version_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;
-- ============================================================
-- 跨批外键（本批未声明，需在父表所在批建完后补加）
--
-- 原因：CREATE TABLE 时父表必须已存在，跨批会报
--   ERROR 1824 Failed to open the referenced table
-- 处理：等全部批次建完后，由 tools/schema/gen_ddl.py --finalize
--       生成统一的补加脚本，或由迁移工具按批次顺序自动处理。
-- ============================================================

--   fk_distribution_publish_task_rel290: distribution_publish_task.tenant_id, workflow_run_id -> sparkrise.distribution_workflow_run.tenant_id, run_id
--   fk_insight_data_import_rel291: insight_data_import.tenant_id, workflow_run_id -> sparkrise.insight_workflow_run.tenant_id, run_id
--   fk_insight_sync_task_rel292: insight_sync_task.tenant_id, workflow_run_id -> sparkrise.insight_workflow_run.tenant_id, run_id
--   fk_insight_report_rel293: insight_report.tenant_id, workflow_run_id -> sparkrise.insight_workflow_run.tenant_id, run_id
--   fk_viral_viral_rel294: viral_viral.tenant_id, workflow_run_id -> sparkrise.viral_workflow_run.tenant_id, run_id
--   fk_conversation_conversation_turn_rel413: conversation_conversation_turn.tenant_id, owner_account_id, conversation_id, run_id -> sparkrise.conversation_workflow_run.tenant_id, private_account_id, conversation_id, run_id
