-- SparkRise v2 · 数据库 DDL（DB-02）
--
-- ⚠️ **本文件由 tools/schema/gen_ddl.py 从 deliverables/26 自动生成，请勿手改。**
--     修改字段请改 26 号文档，然后重跑：
--       python tools/schema/gen_ddl.py --batch DB-02
--
-- 依据：26 §2（统一字段规则）、§3.1（表清单）、§5781（DDL 口径）
-- 单库：sparkrise（九模块表以 account_/asset_/ 前缀区分，非 9 个 schema）
--
-- 本批：DB-02
-- 表数：27
-- 外键：70
-- 源文档 SHA256 前 16 位：73989f964a8ca564

SET NAMES utf8mb4;
USE `sparkrise`;

-- DBT-031 sparkrise.asset_library（素材库与界面项目）
--   容纳多公司/多品牌/多产品业务树的素材与创作安全边界，不同于workspace；不是单品牌子库。
CREATE TABLE IF NOT EXISTS `asset_library` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库与界面项目主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_name` VARCHAR(255) NOT NULL COMMENT '界面项目及素材库名称；素材库与界面项目的业务字段',
  `description` LONGTEXT NULL COMMENT '说明；素材库与界面项目的业务字段',
  `status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'enabled' COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `deleted_at` DATETIME(6) NULL DEFAULT NULL COMMENT '软删除时间，UTC精确到微秒；原时区另列保存',
  `active_name` VARCHAR(255) NULL COMMENT '活动名称唯一性槽，删除后NULL；不是客户端可写字段',
  PRIMARY KEY (`library_id`),
  UNIQUE KEY `uk_library_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_library_workspace_created` (`tenant_id`, `workspace_id`, `created_at`, `library_id`),
  UNIQUE KEY `uk_library_18974d8` (`tenant_id`, `workspace_id`, `active_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-079 sparkrise.asset_business_node（公司品牌产品及通用业务节点）
--   单父树的唯一归属事实；稳定ID不依赖深度/名称。
CREATE TABLE IF NOT EXISTS `asset_business_node` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '可信租户标识；不是公司节点',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库；树不能跨库挂接',
  `node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '稳定节点ID；改名/同库移动不换ID',
  `parent_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '唯一父节点；仅library_root为空',
  `node_type_code` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '活动schema中声明的稳定类型编码',
  `display_name` VARCHAR(255) NULL DEFAULT NULL COMMENT '非根名称；根显示库名且此列NULL',
  `sibling_key` VARCHAR(255) NULL DEFAULT NULL COMMENT '非根归一化同父展示名；根NULL',
  `root_slot` TINYINT UNSIGNED GENERATED ALWAYS AS (IF(parent_node_id IS NULL,1,NULL)) STORED COMMENT '生成列：parent_node_id为NULL时1，否则NULL',
  `attributes` JSON NOT NULL COMMENT 'JS-16：只存类型schema允许的扩展字段，不复制品牌/产品核心字段',
  `status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '节点状态；停用阻断新使用，历史不删除',
  `sort_order` INT NOT NULL DEFAULT 0 COMMENT '同父展示顺序；不影响授权',
  `deleted_at` DATETIME(6) NULL DEFAULT NULL COMMENT '软删时刻；引用/恢复/配置兼容校验后处理',
  `created_at` DATETIME(6) NOT NULL COMMENT 'UTC创建时间',
  `updated_at` DATETIME(6) NOT NULL COMMENT 'UTC更新时间；不可变记录保持创建时间',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '本行乐观锁版本；与库tree_revision不同',
  PRIMARY KEY (`node_id`),
  KEY `idx_business_node_2693a13` (`tenant_id`, `library_id`),
  UNIQUE KEY `uk_business_node_382ba0b` (`tenant_id`, `library_id`, `node_id`),
  UNIQUE KEY `uk_business_node_6b58d0d` (`tenant_id`, `library_id`, `root_slot`),
  UNIQUE KEY `uk_business_node_0958dcb` (`tenant_id`, `library_id`, `parent_node_id`, `sibling_key`),
  KEY `idx_business_node_ff816a4` (`tenant_id`, `library_id`, `parent_node_id`, `sort_order`, `node_id`),
  KEY `idx_business_node_2b7aeca` (`tenant_id`, `library_id`, `parent_node_id`),
  CONSTRAINT `fk_asset_business_node_rel305` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_business_node_rel311` FOREIGN KEY (`tenant_id`, `library_id`, `parent_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-021 sparkrise.asset_brand_profile（品牌档案）
--   品牌语义节点的受控品牌规则；名称/层级由节点拥有。
CREATE TABLE IF NOT EXISTS `asset_brand_profile` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '品牌语义节点所属素材库；品牌不再是库的父级',
  `brand_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '品牌语义节点ID；与business_node.node_id相同，profile一对一，不是第二品牌身份',
  `slogan` VARCHAR(512) NULL DEFAULT '' COMMENT '品牌口号；品牌档案的业务字段',
  `tone_tags` JSON NOT NULL COMMENT '品牌语气标签；品牌档案的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `target_audience` VARCHAR(512) NULL DEFAULT '' COMMENT '品牌目标人群；品牌档案的业务字段',
  `banned_words` JSON NOT NULL COMMENT '品牌禁用词对象{zh:[],en:[]}；分别中文子串与英文词边界；品牌档案字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `brand_colors` JSON NOT NULL COMMENT '品牌颜色列表；品牌档案的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `font_spec` LONGTEXT NULL COMMENT '品牌字体规范；品牌档案的业务字段',
  `logo_rules` JSON NOT NULL COMMENT 'Logo使用规则；品牌档案的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `auth_channels` JSON NOT NULL COMMENT '品牌授权渠道；品牌档案的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `industry` VARCHAR(512) NULL DEFAULT '' COMMENT '行业；品牌档案的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC精确到微秒；原时区另列保存',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `deleted_at` DATETIME(6) NULL DEFAULT NULL COMMENT '软删除时间，UTC精确到微秒；原时区另列保存',
  PRIMARY KEY (`brand_id`),
  UNIQUE KEY `uk_brand_profile_73710b6` (`tenant_id`, `brand_id`),
  UNIQUE KEY `uk_brand_profile_064dee1` (`tenant_id`, `workspace_id`, `brand_id`),
  KEY `idx_brand_profile_6071b37` (`tenant_id`, `library_id`, `brand_id`),
  CONSTRAINT `fk_asset_brand_profile_rel320` FOREIGN KEY (`tenant_id`, `library_id`, `brand_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-080 sparkrise.asset_business_node_closure（业务节点祖先查询投影）
--   由父指针派生的全祖先/自身关系，用于有界子树过滤。
CREATE TABLE IF NOT EXISTS `asset_business_node_closure` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '可信租户标识；不是公司节点',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库；树不能跨库挂接',
  `ancestor_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '祖先节点；含自身',
  `descendant_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '后代节点；含自身',
  `depth` SMALLINT UNSIGNED NOT NULL COMMENT '祖先到后代边数；自身必须0',
  `created_at` DATETIME(6) NOT NULL COMMENT '投影行建立时间',
  PRIMARY KEY (`tenant_id`, `library_id`, `ancestor_node_id`, `descendant_node_id`),
  KEY `idx_business_node_closure_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_business_node_closure_27c153d` (`tenant_id`, `library_id`, `ancestor_node_id`),
  KEY `idx_business_node_closure_fe75ba9` (`tenant_id`, `library_id`, `descendant_node_id`),
  KEY `idx_business_node_closure_e62e272` (`tenant_id`, `library_id`, `descendant_node_id`, `depth`, `ancestor_node_id`),
  CONSTRAINT `fk_asset_business_node_closure_rel306` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_business_node_closure_rel312` FOREIGN KEY (`tenant_id`, `library_id`, `ancestor_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_business_node_closure_rel313` FOREIGN KEY (`tenant_id`, `library_id`, `descendant_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-022 sparkrise.asset_category（素材分类与标签树）
--   库内父子分类和项目标签ID来源。
CREATE TABLE IF NOT EXISTS `asset_category` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `category_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材分类与标签树主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `parent_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '父级分类标识；素材分类与标签树的业务字段',
  `name` VARCHAR(255) NOT NULL COMMENT '名称；素材分类与标签树的业务字段',
  `type_hint` VARCHAR(512) NULL DEFAULT '' COMMENT '素材类型提示；具体允许值见本行枚举规则',
  `sort_order` BIGINT NOT NULL DEFAULT 0 COMMENT '显示排序；素材分类与标签树的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `depth` SMALLINT UNSIGNED NOT NULL COMMENT '分类树深度；素材分类与标签树的业务字段',
  `path_revision` BIGINT UNSIGNED NOT NULL COMMENT '分类路径修订号；素材分类与标签树的业务字段',
  `parent_scope_key` VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '根分类与子分类归一父范围键；与parent_id一致，防根节点NULL唯一键失效',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`category_id`),
  UNIQUE KEY `uk_category_2493933` (`tenant_id`, `category_id`),
  KEY `idx_category_79d8020` (`tenant_id`, `library_id`, `created_at`, `category_id`),
  KEY `idx_category_2693a13` (`tenant_id`, `library_id`),
  UNIQUE KEY `uk_category_b98f05d` (`tenant_id`, `library_id`, `category_id`),
  KEY `idx_category_7055e77` (`tenant_id`, `library_id`, `parent_id`),
  UNIQUE KEY `uk_category_f4d7ef6` (`tenant_id`, `library_id`, `parent_scope_key`, `name`),
  KEY `idx_category_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_category_rel016` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_category_rel187` FOREIGN KEY (`tenant_id`, `library_id`, `parent_id`) REFERENCES `asset_category` (`tenant_id`, `library_id`, `category_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_category_rel323` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-082 sparkrise.asset_company_profile（公司节点业务资料）
--   company语义节点的公司资料；不是安全租户。
CREATE TABLE IF NOT EXISTS `asset_company_profile` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '可信租户标识；不是公司节点',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库；树不能跨库挂接',
  `node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'company节点ID，与business_node一对一',
  `legal_name` VARCHAR(255) NULL DEFAULT NULL COMMENT '公司正式名称；展示名从节点读取',
  `description` LONGTEXT NULL COMMENT '公司业务说明',
  `industry` VARCHAR(128) NULL DEFAULT NULL COMMENT '行业分类',
  `website` VARCHAR(1024) NULL DEFAULT NULL COMMENT '展示用网址；不赋予自动抓取权限',
  `created_at` DATETIME(6) NOT NULL COMMENT 'UTC创建时间',
  `updated_at` DATETIME(6) NOT NULL COMMENT 'UTC更新时间；不可变记录保持创建时间',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '本行乐观锁版本；与库tree_revision不同',
  PRIMARY KEY (`node_id`),
  KEY `idx_company_profile_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_company_profile_382ba0b` (`tenant_id`, `library_id`, `node_id`),
  CONSTRAINT `fk_asset_company_profile_rel308` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_company_profile_rel318` FOREIGN KEY (`tenant_id`, `library_id`, `node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-024 sparkrise.asset_custom_field_def（自定义字段定义）
--   库内白名单字段的稳定field_id当前定义头；definition_version为语义版本，revision为CAS行修订。历史解释由使用时快照承担，精确AS23见31§28。
CREATE TABLE IF NOT EXISTS `asset_custom_field_def` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `field_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '自定义字段定义主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `field_name` VARCHAR(255) NOT NULL COMMENT '自定义字段名称；自定义字段定义的业务字段',
  `field_type` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '自定义字段类型；具体允许值见本行枚举规则',
  `required` TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否必填；自定义字段定义的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `definition_version` BIGINT UNSIGNED NOT NULL COMMENT '字段定义版本；自定义字段定义的业务字段',
  `validation_schema` JSON NOT NULL COMMENT '字段值验证schema；自定义字段定义的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`field_id`),
  UNIQUE KEY `uk_custom_field_def_6ba0b12` (`tenant_id`, `field_id`),
  KEY `idx_custom_field_def_cb6fbe8` (`tenant_id`, `library_id`, `created_at`, `field_id`),
  KEY `idx_custom_field_def_2693a13` (`tenant_id`, `library_id`),
  UNIQUE KEY `uk_custom_field_def_112d21b` (`tenant_id`, `library_id`, `field_id`),
  UNIQUE KEY `uk_custom_field_def_cb29873` (`tenant_id`, `library_id`, `field_name`, `definition_version`),
  KEY `idx_custom_field_def_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_custom_field_def_rel043` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_custom_field_def_rel332` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-025 sparkrise.asset_custom_field_value（自定义字段值）
--   定义版本下的业务参数值；外域仅授权命令写。
CREATE TABLE IF NOT EXISTS `asset_custom_field_value` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `field_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '资产域自定义字段定义标识',
  `owner_type` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '业务对象类型；具体允许值见本行枚举规则',
  `owner_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '按owner_type解释的业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `field_value` JSON NOT NULL COMMENT '按定义类型编码的JSON值；自定义字段值的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `value_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '自定义字段值主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `definition_version` BIGINT UNSIGNED NOT NULL COMMENT '字段定义版本；自定义字段值的业务字段',
  `owner_service` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '业务拥有模块；自定义字段值的业务字段',
  `owner_revision` BIGINT UNSIGNED NOT NULL COMMENT '业务对象版本；自定义字段值的业务字段',
  `definition_snapshot` JSON NOT NULL COMMENT '填值时字段名/类型/required/验证schema/定义版本完整快照，旧定义修改后仍可解释历史值',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`value_id`),
  UNIQUE KEY `uk_custom_field_value_1ec3963` (`tenant_id`, `value_id`),
  KEY `idx_custom_field_value_6c8ae44` (`tenant_id`, `library_id`, `created_at`, `value_id`),
  KEY `idx_custom_field_value_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_custom_field_value_112d21b` (`tenant_id`, `library_id`, `field_id`),
  UNIQUE KEY `uk_custom_field_value_ee9e804` (`tenant_id`, `field_id`, `definition_version`, `owner_service`, `owner_type`, `owner_id`, `owner_revision`),
  KEY `idx_custom_field_value_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_custom_field_value_rel046` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_custom_field_value_rel209` FOREIGN KEY (`tenant_id`, `library_id`, `field_id`) REFERENCES `asset_custom_field_def` (`tenant_id`, `library_id`, `field_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_custom_field_value_rel333` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-077 sparkrise.asset_hierarchy_schema（不可变业务层级配置）
--   库内节点类型、允许父子边、表单与上下文解析规则版本。
CREATE TABLE IF NOT EXISTS `asset_hierarchy_schema` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '可信租户标识；不是公司节点',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库；树不能跨库挂接',
  `schema_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '层级配置版本标识',
  `version_no` BIGINT UNSIGNED NOT NULL COMMENT '库内递增配置版本号',
  `status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '配置状态',
  `definition` JSON NOT NULL COMMENT 'JS-16：受控节点类型/边/表单/语义profile和上下文规则',
  `definition_hash` BINARY(32) NOT NULL COMMENT '规范化definition的SHA256',
  `sealed_at` DATETIME(6) NULL DEFAULT NULL COMMENT '封版时间；sealed后definition不可改',
  `created_at` DATETIME(6) NOT NULL COMMENT 'UTC创建时间',
  `updated_at` DATETIME(6) NOT NULL COMMENT 'UTC更新时间；不可变记录保持创建时间',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '本行乐观锁版本；与库tree_revision不同',
  PRIMARY KEY (`schema_id`),
  KEY `idx_hierarchy_schema_2693a13` (`tenant_id`, `library_id`),
  UNIQUE KEY `uk_hierarchy_schema_4ef906a` (`tenant_id`, `library_id`, `version_no`),
  UNIQUE KEY `uk_hierarchy_schema_9fc6c0e` (`tenant_id`, `library_id`, `schema_id`),
  CONSTRAINT `fk_asset_hierarchy_schema_rel303` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-078 sparkrise.asset_business_hierarchy（素材库业务层级状态）
--   每库一个活动schema、树版本与授权版本的串行变更控制点。
CREATE TABLE IF NOT EXISTS `asset_business_hierarchy` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '可信租户标识；不是公司节点',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库；树不能跨库挂接',
  `hierarchy_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '层级聚合标识',
  `active_schema_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '当前唯一活动配置版本；初始化事务中可空，ready必须非空',
  `tree_revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '整库结构版本；节点增删/移动/类型调整/影响上下文的变更时递增',
  `authz_revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '本库层级授权缓存版本；结构/停用变更递增',
  `status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '层级服务状态',
  `max_depth` SMALLINT UNSIGNED NOT NULL DEFAULT 8 COMMENT '从根depth=0计算；初期设计上限8，不是无限层级',
  `max_nodes` INT UNSIGNED NOT NULL DEFAULT 10000 COMMENT '库内节点数量设计上限；超过拒绝而非静默截断',
  `created_at` DATETIME(6) NOT NULL COMMENT 'UTC创建时间',
  `updated_at` DATETIME(6) NOT NULL COMMENT 'UTC更新时间；不可变记录保持创建时间',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '本行乐观锁版本；与库tree_revision不同',
  PRIMARY KEY (`hierarchy_id`),
  KEY `idx_business_hierarchy_2693a13` (`tenant_id`, `library_id`),
  UNIQUE KEY `uk_business_hierarchy_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_business_hierarchy_b728274` (`tenant_id`, `library_id`, `active_schema_id`),
  CONSTRAINT `fk_asset_business_hierarchy_rel304` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_business_hierarchy_rel310` FOREIGN KEY (`tenant_id`, `library_id`, `active_schema_id`) REFERENCES `asset_hierarchy_schema` (`tenant_id`, `library_id`, `schema_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-081 sparkrise.asset_hierarchy_change（层级变更不可变审计）
--   预检后原子应用的结构/配置变更与逆向变更证据。
CREATE TABLE IF NOT EXISTS `asset_hierarchy_change` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '可信租户标识；不是公司节点',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库；树不能跨库挂接',
  `change_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '变更标识',
  `command_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '已授权幂等命令标识',
  `operation` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '白名单变更动作',
  `target_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '目标节点；schema激活对应库根',
  `before_tree_revision` BIGINT UNSIGNED NOT NULL COMMENT '预检与提交所依据的旧树版本',
  `after_tree_revision` BIGINT UNSIGNED NOT NULL COMMENT '应用后版本；影响结构/上下文时必须增加',
  `before_schema_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '变更前配置版本',
  `after_schema_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '变更后配置版本',
  `change_body` JSON NOT NULL COMMENT 'JS-16：最小变更前后、影响集/hash、审批/权限版本与重建水位',
  `inverse_of_change_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '补偿变更引用原变更；不覆盖原行',
  `actor_account_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '受权操作者；逻辑引用account身份',
  `trace_id` VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '追踪ID',
  `applied_at` DATETIME(6) NOT NULL COMMENT '原子提交时刻',
  PRIMARY KEY (`change_id`),
  KEY `idx_hierarchy_change_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_hierarchy_change_b24294f` (`tenant_id`, `library_id`, `before_schema_id`),
  KEY `idx_hierarchy_change_c37e45a` (`tenant_id`, `library_id`, `after_schema_id`),
  KEY `idx_hierarchy_change_2de9f28` (`tenant_id`, `library_id`, `target_node_id`),
  KEY `idx_hierarchy_change_2d23601` (`tenant_id`, `library_id`, `inverse_of_change_id`),
  UNIQUE KEY `uk_hierarchy_change_ac2bdde` (`tenant_id`, `library_id`, `change_id`),
  UNIQUE KEY `uk_hierarchy_change_9e4830e` (`tenant_id`, `library_id`, `command_id`),
  CONSTRAINT `fk_asset_hierarchy_change_rel307` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_hierarchy_change_rel314` FOREIGN KEY (`tenant_id`, `library_id`, `before_schema_id`) REFERENCES `asset_hierarchy_schema` (`tenant_id`, `library_id`, `schema_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_hierarchy_change_rel315` FOREIGN KEY (`tenant_id`, `library_id`, `after_schema_id`) REFERENCES `asset_hierarchy_schema` (`tenant_id`, `library_id`, `schema_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_hierarchy_change_rel316` FOREIGN KEY (`tenant_id`, `library_id`, `target_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_hierarchy_change_rel317` FOREIGN KEY (`tenant_id`, `library_id`, `inverse_of_change_id`) REFERENCES `asset_hierarchy_change` (`tenant_id`, `library_id`, `change_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-029 sparkrise.asset_index_version（文本或视觉索引版本）
--   单模型向量空间、维度/度量/水位与活动alias。
CREATE TABLE IF NOT EXISTS `asset_index_version` (
  `index_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '文本或视觉索引版本主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `index_kind` VARCHAR(32) NOT NULL COMMENT '向量索引类别；具体允许值见本行枚举规则',
  `collection_alias` VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '逻辑索引别名；文本或视觉索引版本的业务字段',
  `physical_collection` VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '物理向量集合名称；文本或视觉索引版本的业务字段',
  `embedding_model_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '检索向量模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `dimensions` INT UNSIGNED NOT NULL COMMENT '向量维度；文本或视觉索引版本的业务字段',
  `distance_metric` VARCHAR(24) NOT NULL COMMENT '向量距离度量；文本或视觉索引版本的业务字段',
  `tokenizer_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '分词器版本；文本或视觉索引版本的业务字段',
  `status` VARCHAR(16) NOT NULL COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `source_watermark` VARCHAR(255) NULL DEFAULT NULL COMMENT '来源同步水位；文本或视觉索引版本的业务字段',
  `activated_at` DATETIME(6) NULL DEFAULT NULL COMMENT '版本激活时间，UTC精确到微秒；原时区另列保存',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `scope_key` VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '受控工作空间/素材库范围键：workspace:<id>或library:<id>，不得由客户端任意指定',
  `active_alias` VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL COMMENT '活动索引唯一槽；配合tenant/scope_key/index_kind唯一，非客户端写入',
  `index_config` JSON NOT NULL COMMENT '不可变索引配置快照：命名dense/sparse向量、BM25/分词器及版本、RRF参数、过滤payload索引与配置schema_version',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  `hierarchy_projection_revision` BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '已完成业务节点授权/祖先投影的树版本；0表示尚未追平',
  PRIMARY KEY (`index_version_id`),
  UNIQUE KEY `uk_index_version_30ea7da` (`tenant_id`, `index_version_id`),
  KEY `idx_index_version_93c57df` (`tenant_id`, `library_id`, `created_at`, `index_version_id`),
  KEY `idx_index_version_096665d` (`tenant_id`, `library_id`, `index_kind`, `status`),
  KEY `idx_index_version_2693a13` (`tenant_id`, `library_id`),
  UNIQUE KEY `uk_index_version_4445ba4` (`tenant_id`, `scope_key`, `index_kind`, `active_alias`),
  KEY `idx_index_version_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_index_version_rel143` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_index_version_rel362` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-028 sparkrise.asset_index_sync_task（索引同步任务）
--   来源修订到指定索引的幂等更新/删除/撤权。
CREATE TABLE IF NOT EXISTS `asset_index_sync_task` (
  `sync_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '索引同步任务主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `index_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '文本或视觉索引版本标识；参见本表关系/跨域引用约束',
  `source_type` VARCHAR(32) NOT NULL COMMENT '来源类型；索引同步任务的业务字段',
  `source_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '来源业务对象标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `source_revision` BIGINT UNSIGNED NOT NULL COMMENT '来源业务修订号；索引同步任务的业务字段',
  `operation` VARCHAR(16) NOT NULL COMMENT '操作类型；具体允许值见本行枚举规则',
  `event_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '客户产品埋点标识；参见本表关系/跨域引用约束',
  `status` VARCHAR(16) NOT NULL COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `attempts` INT UNSIGNED NOT NULL COMMENT '投递或处理尝试次数；索引同步任务的业务字段',
  `next_attempt_at` DATETIME(6) NOT NULL COMMENT '下次重试时间，UTC精确到微秒；原时区另列保存',
  `error_code` VARCHAR(32) NULL DEFAULT NULL COMMENT '标准错误码；索引同步任务的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  `target_tree_revision` BIGINT UNSIGNED NOT NULL DEFAULT 0 COMMENT '本次层级投影任务固定的目标树版本；不追随最新值覆盖',
  `applied_tree_revision` BIGINT UNSIGNED NULL DEFAULT NULL COMMENT '本任务实际已应用并核对的树版本；未确认前NULL',
  PRIMARY KEY (`sync_id`),
  UNIQUE KEY `uk_index_sync_task_86f769b` (`tenant_id`, `sync_id`),
  KEY `idx_index_sync_task_ea456ad` (`tenant_id`, `library_id`, `created_at`, `sync_id`),
  UNIQUE KEY `uk_index_sync_task_1b3a4e6` (`tenant_id`, `index_version_id`, `source_type`, `source_id`, `source_revision`, `operation`),
  KEY `idx_index_sync_task_9df0797` (`status`, `next_attempt_at`),
  KEY `idx_index_sync_task_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_index_sync_task_30ea7da` (`tenant_id`, `index_version_id`),
  KEY `idx_index_sync_task_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_index_sync_task_rel146` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_index_sync_task_rel216` FOREIGN KEY (`tenant_id`, `index_version_id`) REFERENCES `asset_index_version` (`tenant_id`, `index_version_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_index_sync_task_rel363` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-032 sparkrise.asset_migration_record（资产复制迁移记录）
--   来源/目标库、授权、版本、command和结果映射。
CREATE TABLE IF NOT EXISTS `asset_migration_record` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `migration_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '资产复制迁移记录主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `object_type` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '对象类型；具体允许值见本行枚举规则',
  `object_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '对象存储清单标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `from_library` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '来源库标识；资产复制迁移记录的业务字段',
  `to_library` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '目标库标识；资产复制迁移记录的业务字段',
  `action` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '操作动作；具体允许值见本行枚举规则',
  `new_object_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '复制/迁移后的目标对象标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `command_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '幂等业务命令标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `status` VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `source_revision` BIGINT UNSIGNED NOT NULL COMMENT '来源业务修订号；资产复制迁移记录的业务字段',
  `result_mapping` JSON NOT NULL COMMENT '目标实体映射结果；资产复制迁移记录的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `approved_by` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '批准该高风险操作的登录账号ID，须核验权限与输入版本',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`migration_id`),
  UNIQUE KEY `uk_migration_record_332ddb5` (`tenant_id`, `migration_id`),
  KEY `idx_migration_record_2b38a59` (`tenant_id`, `library_id`, `created_at`, `migration_id`),
  KEY `idx_migration_record_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_migration_record_c9375f5` (`tenant_id`, `from_library`),
  KEY `idx_migration_record_02e81da` (`tenant_id`, `to_library`),
  UNIQUE KEY `uk_migration_record_edcad8c` (`tenant_id`, `command_id`),
  KEY `idx_migration_record_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_migration_record_rel049` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_migration_record_rel210` FOREIGN KEY (`tenant_id`, `from_library`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_migration_record_rel211` FOREIGN KEY (`tenant_id`, `to_library`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_migration_record_rel334` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-033 sparkrise.asset_model_access_policy（模型选用权限）
--   库/工作空间的模型阶段许可与单一默认模型。
CREATE TABLE IF NOT EXISTS `asset_model_access_policy` (
  `policy_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '模型选用权限主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `model_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `stage` VARCHAR(32) NOT NULL COMMENT '解析或模型阶段编码；模型选用权限的业务字段',
  `enabled` TINYINT(1) NOT NULL COMMENT '是否启用；模型选用权限的业务字段',
  `budget_policy_ref` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '可空逻辑引用sparkrise.account_business_policy.policy_id，policy_key必须model_budget，且catalog_scope允许本租户使用',
  `policy_version` BIGINT UNSIGNED NOT NULL COMMENT '策略版本；模型选用权限的业务字段',
  `scope_key` VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '受控工作空间/素材库范围键；workspace级仅在library_id为NULL时使用',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `is_default` TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否为本范围阶段默认模型；模型选用权限的业务字段',
  `default_stage` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NULL COMMENT '默认模型唯一性槽；模型选用权限的业务字段',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`policy_id`),
  UNIQUE KEY `uk_model_access_policy_5e0f35a` (`tenant_id`, `policy_id`),
  KEY `idx_model_access_policy_a49591d` (`tenant_id`, `library_id`, `created_at`, `policy_id`),
  UNIQUE KEY `uk_model_access_policy_0006c8b` (`tenant_id`, `scope_key`, `model_version_id`, `stage`),
  KEY `idx_model_access_policy_32becfe` (`tenant_id`, `workspace_id`, `library_id`, `enabled`),
  KEY `idx_model_access_policy_2693a13` (`tenant_id`, `library_id`),
  UNIQUE KEY `uk_model_access_policy_ab125ce` (`tenant_id`, `scope_key`, `default_stage`),
  KEY `idx_model_access_policy_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_model_access_policy_rel149` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_model_access_policy_rel364` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-034 sparkrise.asset_object_manifest（对象存储清单）
--   上传/检疫/可用/删除状态及大小、hash、版本。
CREATE TABLE IF NOT EXISTS `asset_object_manifest` (
  `object_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '对象存储清单主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `bucket_alias` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '受控存储桶别名；对象存储清单的业务字段',
  `object_key` VARCHAR(1024) NOT NULL COMMENT '对象存储键；对象存储清单的业务字段',
  `key_hash` BINARY(32) NOT NULL COMMENT 'SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `size_bytes` BIGINT UNSIGNED NULL DEFAULT NULL COMMENT '对象大小；对象存储清单的业务字段；单位byte，必须非负',
  `mime` VARCHAR(128) NULL DEFAULT NULL COMMENT '对象媒体类型；对象存储清单的业务字段',
  `object_version` VARCHAR(255) NULL DEFAULT NULL COMMENT '存储后端对象版本；对象存储清单的业务字段',
  `purpose` VARCHAR(32) NOT NULL COMMENT '资源使用目的；对象存储清单的业务字段',
  `status` VARCHAR(24) NOT NULL COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `owner_service` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '业务拥有模块；对象存储清单的业务字段',
  `owner_run_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '拥有该动作的业务运行标识；对象存储清单的业务字段',
  `attempt_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '本域执行尝试标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `lease_epoch` BIGINT UNSIGNED NULL DEFAULT NULL COMMENT '单调租约版本；对象存储清单的业务字段',
  `expires_at` DATETIME(6) NULL DEFAULT NULL COMMENT '过期时间，UTC精确到微秒；原时区另列保存',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `sha256` BINARY(32) NULL DEFAULT NULL COMMENT '原始内容SHA256指纹；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `object_etag` VARCHAR(255) NULL DEFAULT NULL COMMENT '存储后端ETag；对象存储清单的业务字段',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`object_id`),
  UNIQUE KEY `uk_object_manifest_a084be3` (`tenant_id`, `object_id`),
  KEY `idx_object_manifest_c40d6a3` (`tenant_id`, `library_id`, `created_at`, `object_id`),
  UNIQUE KEY `uk_object_manifest_62442a6` (`bucket_alias`, `key_hash`),
  KEY `idx_object_manifest_33cb5e0` (`tenant_id`, `status`, `created_at`),
  KEY `idx_object_manifest_d5e123d` (`status`, `expires_at`),
  KEY `idx_object_manifest_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_object_manifest_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_object_manifest_rel140` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_object_manifest_rel361` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-020 sparkrise.asset_avatar（数字人形象）
--   参数化形象配置与授权证据；不冒充真实驱动引擎。
CREATE TABLE IF NOT EXISTS `asset_avatar` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `avatar_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '数字人形象主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `avatar_name` VARCHAR(255) NOT NULL COMMENT '数字人形象名称；数字人形象的业务字段',
  `params` JSON NOT NULL COMMENT '数字人参数快照；数字人形象的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `auth_expire` DATETIME(6) NOT NULL COMMENT '授权到期时间；数字人形象的业务字段',
  `channels` JSON NOT NULL COMMENT '授权渠道列表；数字人形象的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `copyright` VARCHAR(512) NULL DEFAULT '' COMMENT '数字人权利声明；数字人形象的业务字段',
  `status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'enabled' COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `params_schema_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '参数schema版本；数字人形象的业务字段',
  `params_hash` BINARY(32) NOT NULL COMMENT 'SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `rights_status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '权利校验状态；具体允许值见本行枚举规则',
  `license_evidence_object_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '许可证据对象清单标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `deleted_at` DATETIME(6) NULL DEFAULT NULL COMMENT '软删除时间，UTC精确到微秒；原时区另列保存',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`avatar_id`),
  UNIQUE KEY `uk_avatar_a0a1d0a` (`tenant_id`, `avatar_id`),
  KEY `idx_avatar_cb8412d` (`tenant_id`, `library_id`, `created_at`, `avatar_id`),
  KEY `idx_avatar_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_avatar_83da68c` (`tenant_id`, `license_evidence_object_id`),
  KEY `idx_avatar_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_avatar_rel037` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_avatar_rel200` FOREIGN KEY (`tenant_id`, `license_evidence_object_id`) REFERENCES `asset_object_manifest` (`tenant_id`, `object_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_avatar_rel330` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-030 sparkrise.asset_knowledge（知识资料）
--   文本/对象来源、许可和解析/索引版本入口。
CREATE TABLE IF NOT EXISTS `asset_knowledge` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `knowledge_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '知识资料主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `title` VARCHAR(255) NOT NULL COMMENT '标题；知识资料的业务字段',
  `source_type` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'other' COMMENT '来源类型；具体允许值见本行枚举规则',
  `content` LONGTEXT NOT NULL COMMENT '资料正文；知识资料的业务字段',
  `content_key` VARCHAR(1024) NULL DEFAULT '' COMMENT '资料正文对象键；知识资料的业务字段',
  `parse_status` VARCHAR(512) NOT NULL DEFAULT 'parsing' COMMENT '解析业务状态；具体允许值见本行枚举规则',
  `tags` JSON NOT NULL COMMENT '手工标签；知识资料的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `error_code` VARCHAR(512) NULL DEFAULT '' COMMENT '标准错误码；知识资料的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `source_revision` BIGINT UNSIGNED NOT NULL COMMENT '来源业务修订号；知识资料的业务字段',
  `source_hash` BINARY(32) NOT NULL COMMENT '来源原始内容指纹；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `object_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '对象存储清单标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `license_evidence_object_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '许可证据对象清单标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `license_snapshot` JSON NOT NULL COMMENT '使用时许可快照；知识资料的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `rights_status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '权利校验状态；具体允许值见本行枚举规则',
  `deleted_at` DATETIME(6) NULL DEFAULT NULL COMMENT '软删除时间，UTC精确到微秒；原时区另列保存',
  `workflow_run_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `index_status` VARCHAR(24) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '检索可用状态；具体允许值见本行枚举规则',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`knowledge_id`),
  UNIQUE KEY `uk_knowledge_f8d9b84` (`tenant_id`, `knowledge_id`),
  KEY `idx_knowledge_ae84882` (`tenant_id`, `library_id`, `created_at`, `knowledge_id`),
  KEY `idx_knowledge_2693a13` (`tenant_id`, `library_id`),
  UNIQUE KEY `uk_knowledge_5d1497d` (`tenant_id`, `library_id`, `knowledge_id`),
  KEY `idx_knowledge_a084be3` (`tenant_id`, `object_id`),
  KEY `idx_knowledge_83da68c` (`tenant_id`, `license_evidence_object_id`),
  KEY `idx_knowledge_9acb10f` (`tenant_id`, `workflow_run_id`),
  KEY `idx_knowledge_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_knowledge_rel034` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_knowledge_rel198` FOREIGN KEY (`tenant_id`, `object_id`) REFERENCES `asset_object_manifest` (`tenant_id`, `object_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_knowledge_rel199` FOREIGN KEY (`tenant_id`, `license_evidence_object_id`) REFERENCES `asset_object_manifest` (`tenant_id`, `object_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_knowledge_rel329` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-083 sparkrise.asset_product_profile（产品节点业务资料）
--   product语义节点的卖点/价格/展示输入，不随层级数量变化。
CREATE TABLE IF NOT EXISTS `asset_product_profile` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '可信租户标识；不是公司节点',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库；树不能跨库挂接',
  `node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT 'product节点ID，与business_node一对一',
  `product_code` VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '可选内部产品编码；允许不同公司/品牌重复，用于检索，不代替稳定node_id',
  `description` LONGTEXT NULL COMMENT '产品说明',
  `selling_points` JSON NOT NULL COMMENT '受控卖点数组；不得作为已验证事实自动对外宣称',
  `product_views` JSON NOT NULL COMMENT '展示角度/对象引用，按许可验证；从原brand字段移入',
  `price_amount` DECIMAL(18,6) NULL DEFAULT NULL COMMENT '展示价格；不作为客户点数/供应商成本',
  `currency` CHAR(3) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '价格币种；与price_amount同时为空或非空',
  `scenes` JSON NOT NULL COMMENT '适用场景列表',
  `claims_evidence` JSON NOT NULL COMMENT '功效/卖点证据引用与审核状态，私有对象鉴权',
  `created_at` DATETIME(6) NOT NULL COMMENT 'UTC创建时间',
  `updated_at` DATETIME(6) NOT NULL COMMENT 'UTC更新时间；不可变记录保持创建时间',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '本行乐观锁版本；与库tree_revision不同',
  PRIMARY KEY (`node_id`),
  KEY `idx_product_profile_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_product_profile_382ba0b` (`tenant_id`, `library_id`, `node_id`),
  KEY `idx_product_profile_code` (`tenant_id`, `library_id`, `product_code`, `node_id`),
  CONSTRAINT `fk_asset_product_profile_rel309` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_product_profile_rel319` FOREIGN KEY (`tenant_id`, `library_id`, `node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-038 sparkrise.plan_plan（营销规划）
--   目标/因素/预算/日历生成输入及确认状态。
CREATE TABLE IF NOT EXISTS `plan_plan` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `plan_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '营销规划主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `product_stage` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '产品生命周期阶段；具体允许值见本行枚举规则',
  `audience` VARCHAR(512) NOT NULL COMMENT '目标用户人群；营销规划的业务字段',
  `scenes` JSON NOT NULL COMMENT '使用场景列表；营销规划的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL；原始需求可选，未填由应用按注册schema显式写空集合/对象，NOT NULL不代表表单必填',
  `selling_points` JSON NOT NULL COMMENT '核心卖点列表；营销规划的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `content_style` JSON NOT NULL COMMENT '内容风格；营销规划的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL；原始需求可选，未填由应用按注册schema显式写空集合/对象，NOT NULL不代表表单必填',
  `platforms` JSON NOT NULL COMMENT '目标平台列表；营销规划的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL；原始需求可选，未填由应用按注册schema显式写空集合/对象，NOT NULL不代表表单必填',
  `plan_period` VARCHAR(512) NOT NULL COMMENT '规划周期描述；营销规划的业务字段',
  `period_start` DATE NULL DEFAULT NULL COMMENT '规划周期开始日期；营销规划的业务字段',
  `period_end` DATE NULL DEFAULT NULL COMMENT '规划周期结束日期；营销规划的业务字段',
  `status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'draft' COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `budget` DECIMAL(18,6) NULL DEFAULT NULL COMMENT '营销预算金额；营销规划的业务字段；精确十进制金额，币种由currency或pricing_currency说明',
  `activity_mechanism` VARCHAR(512) NULL DEFAULT '' COMMENT '活动机制；营销规划的业务字段',
  `competitor` LONGTEXT NULL COMMENT '原有竞品信息自由文本，完整保留，不能直接当JSON解析',
  `priority_products` JSON NOT NULL COMMENT '优先推广产品；营销规划的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `season_node` VARCHAR(512) NULL DEFAULT '' COMMENT '季节及营销节点；营销规划的业务字段',
  `brand_constraints` LONGTEXT NULL COMMENT '原有品牌约束自由文本，完整保留，不能直接当JSON解析',
  `custom_fields` JSON NOT NULL COMMENT '使用时自定义字段快照；营销规划的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `knowledge_ids` JSON NOT NULL COMMENT '知识来源ID兼容列表；营销规划的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `suggestion_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '分析域iteration_suggestion建议标识，跨服务时为逻辑引用',
  `error_code` VARCHAR(512) NULL DEFAULT '' COMMENT '标准错误码；营销规划的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC精确到微秒；原时区另列保存',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `model_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `model_snapshot` JSON NOT NULL COMMENT '使用时模型能力快照；营销规划的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `workflow_run_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '本域工作流运行标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `last_run_version` BIGINT UNSIGNED NOT NULL COMMENT '已同步的运行状态版本；营销规划的业务字段',
  `prompt_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '提示词版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `workflow_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '工作流定义版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `input_snapshot` JSON NOT NULL COMMENT '固定的工作流输入快照；营销规划的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `pricing_currency` CHAR(3) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '营销预算币种；营销规划的业务字段',
  `confirmed_by` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '确认人账号标识；营销规划的业务字段',
  `confirmed_at` DATETIME(6) NULL DEFAULT NULL COMMENT '人工确认时间；营销规划的业务字段',
  `deleted_at` DATETIME(6) NULL DEFAULT NULL COMMENT '软删除时间，UTC精确到微秒；原时区另列保存',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`plan_id`),
  UNIQUE KEY `uk_plan_001fff6` (`tenant_id`, `plan_id`),
  KEY `idx_plan_91077fb` (`tenant_id`, `library_id`, `created_at`, `plan_id`),
  UNIQUE KEY `uk_plan_28cf6fd` (`tenant_id`, `library_id`, `plan_id`),
  KEY `idx_plan_9acb10f` (`tenant_id`, `workflow_run_id`),
  KEY `idx_plan_922354d` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-016 sparkrise.asset_asset（素材主档）
--   素材当前版本入口与列表投影，不覆盖历史版本。
CREATE TABLE IF NOT EXISTS `asset_asset` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `asset_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材主档主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `category_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '分类标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `asset_type` VARCHAR(512) NOT NULL COMMENT '素材类型；具体允许值见本行枚举规则',
  `file_key` VARCHAR(1024) NOT NULL COMMENT '稳定对象键投影；素材主档的业务字段',
  `sha256` BINARY(32) NOT NULL COMMENT '原始内容SHA256指纹；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `size_bytes` BIGINT NOT NULL DEFAULT 0 COMMENT '对象大小；素材主档的业务字段；单位byte，必须非负',
  `duration_sec` DOUBLE NOT NULL DEFAULT 0 COMMENT '媒体时长；素材主档的业务字段；单位秒，起止边界/非负约束必须验证',
  `tags` JSON NOT NULL COMMENT '手工标签；素材主档的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `ai_tags` JSON NOT NULL COMMENT '模型标签；素材主档的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'pending' COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `version` BIGINT NOT NULL DEFAULT 1 COMMENT '当前版本号投影；素材主档的业务字段',
  `uploader` VARCHAR(512) NOT NULL COMMENT '上传人标识；素材主档的业务字段',
  `license` LONGTEXT NULL COMMENT '查询接口版权声明文案投影，保留原文；权威可用性由asset_license及版本许可快照判定',
  `auth_expire` DATETIME(6) NULL DEFAULT NULL COMMENT '授权到期时间；素材主档的业务字段；查询展示快照/投影，不替代版本许可、登记来源和真实审核',
  `channels` JSON NOT NULL COMMENT '授权渠道列表；素材主档的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL；查询展示快照/投影，不替代版本许可、登记来源和真实审核',
  `commercial` TINYINT(1) NOT NULL DEFAULT 1 COMMENT '是否允许商业使用；素材主档的业务字段；查询展示快照/投影，不替代版本许可、登记来源和真实审核',
  `angles_3d` JSON NOT NULL COMMENT '多角度预览元数据；素材主档的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `project_tags` JSON NOT NULL COMMENT '项目标签分类ID列表；素材主档的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `degraded` TINYINT(1) NOT NULL DEFAULT 0 COMMENT '是否降级处理；素材主档的业务字段',
  `error_code` VARCHAR(512) NULL DEFAULT '' COMMENT '标准错误码；素材主档的业务字段',
  `deleted_at` DATETIME(6) NULL DEFAULT NULL COMMENT '软删除时间，UTC精确到微秒；原时区另列保存',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC精确到微秒；原时区另列保存',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `current_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '当前有效版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `rights_status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '权利校验状态；具体允许值见本行枚举规则',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`asset_id`),
  UNIQUE KEY `uk_asset_f4b2751` (`tenant_id`, `asset_id`),
  KEY `idx_asset_ae19829` (`tenant_id`, `library_id`, `created_at`, `asset_id`),
  KEY `idx_asset_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_asset_b98f05d` (`tenant_id`, `library_id`, `category_id`),
  UNIQUE KEY `uk_asset_07b259e` (`tenant_id`, `library_id`, `asset_id`),
  KEY `idx_asset_23e5eb6` (`tenant_id`, `asset_id`, `current_version_id`),
  UNIQUE KEY `uk_asset_03613d0` (`tenant_id`, `library_id`, `business_node_id`, `sha256`),
  KEY `idx_asset_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_asset_rel019` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_asset_rel188` FOREIGN KEY (`tenant_id`, `library_id`, `category_id`) REFERENCES `asset_category` (`tenant_id`, `library_id`, `category_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_asset_rel324` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-017 sparkrise.asset_asset_license（素材版本许可）
--   版权人、证据、商业使用渠道与许可期限。
CREATE TABLE IF NOT EXISTS `asset_asset_license` (
  `license_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材版本许可主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '租户标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '工作空间标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `asset_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `license_version` INT UNSIGNED NOT NULL COMMENT '许可版本；素材版本许可的业务字段',
  `commercial` TINYINT(1) NOT NULL COMMENT '是否允许商业使用；素材版本许可的业务字段',
  `valid_from` DATETIME(6) NULL DEFAULT NULL COMMENT '许可生效时间；素材版本许可的业务字段',
  `valid_until` DATETIME(6) NULL DEFAULT NULL COMMENT '许可失效时间；素材版本许可的业务字段',
  `channels` JSON NOT NULL COMMENT '授权渠道列表；素材版本许可的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `rights_holder` VARCHAR(255) NOT NULL COMMENT '权利持有人；素材版本许可的业务字段',
  `evidence_object_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '证据对象清单标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `status` VARCHAR(16) NOT NULL COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  PRIMARY KEY (`license_id`),
  UNIQUE KEY `uk_asset_license_34fa49b` (`tenant_id`, `license_id`),
  UNIQUE KEY `uk_asset_license_b24e563` (`tenant_id`, `asset_version_id`, `license_version`),
  KEY `idx_asset_license_043faf6` (`tenant_id`, `status`, `valid_until`),
  KEY `idx_asset_license_511f23f` (`tenant_id`, `evidence_object_id`),
  KEY `idx_asset_license_34dd1e7` (`tenant_id`, `workspace_id`, `asset_version_id`),
  CONSTRAINT `fk_asset_asset_license_rel205` FOREIGN KEY (`tenant_id`, `evidence_object_id`) REFERENCES `asset_object_manifest` (`tenant_id`, `object_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-019 sparkrise.asset_asset_version（素材不可变版本）
--   对象、指纹、长度和使用许可快照。
CREATE TABLE IF NOT EXISTS `asset_asset_version` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材不可变版本主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `asset_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `version_no` BIGINT UNSIGNED NOT NULL COMMENT '业务版本序号；素材不可变版本的业务字段',
  `file_key` VARCHAR(1024) NOT NULL COMMENT '稳定对象键投影；素材不可变版本的业务字段',
  `sha256` BINARY(32) NOT NULL COMMENT '原始内容SHA256指纹；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `size_bytes` BIGINT NOT NULL DEFAULT 0 COMMENT '对象大小；素材不可变版本的业务字段；单位byte，必须非负',
  `note` VARCHAR(512) NULL DEFAULT '' COMMENT '版本说明；素材不可变版本的业务字段',
  `operator` VARCHAR(512) NOT NULL COMMENT '操作账号标识；素材不可变版本的业务字段',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `object_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '对象存储清单标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `mime` VARCHAR(128) NOT NULL COMMENT '对象媒体类型；素材不可变版本的业务字段',
  `license_snapshot` JSON NOT NULL COMMENT '使用时许可快照；素材不可变版本的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `source_revision` BIGINT UNSIGNED NOT NULL COMMENT '来源业务修订号；素材不可变版本的业务字段',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`version_id`),
  UNIQUE KEY `uk_asset_version_0308b1d` (`tenant_id`, `version_id`),
  KEY `idx_asset_version_0766b87` (`tenant_id`, `library_id`, `created_at`, `version_id`),
  KEY `idx_asset_version_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_asset_version_07b259e` (`tenant_id`, `library_id`, `asset_id`),
  UNIQUE KEY `uk_asset_version_9f5cd03` (`tenant_id`, `asset_id`, `version_id`),
  KEY `idx_asset_version_a084be3` (`tenant_id`, `object_id`),
  UNIQUE KEY `uk_asset_version_fce4be4` (`tenant_id`, `workspace_id`, `version_id`),
  UNIQUE KEY `uk_asset_version_a9b5cea` (`tenant_id`, `asset_id`, `version_no`),
  KEY `idx_asset_version_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  KEY `idx_asset_version_uid_scope` (`tenant_id`, `library_id`, `business_node_id`, `sha256`, `version_id`),
  CONSTRAINT `fk_asset_asset_version_rel022` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_asset_version_rel192` FOREIGN KEY (`tenant_id`, `object_id`) REFERENCES `asset_object_manifest` (`tenant_id`, `object_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_asset_version_rel325` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-023 sparkrise.asset_chunk（检索分块元数据）
--   素材/知识分块、时间码、索引版本和向量点ID。
CREATE TABLE IF NOT EXISTS `asset_chunk` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `chunk_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '检索分块元数据主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `source_type` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '来源类型；具体允许值见本行枚举规则',
  `asset_uid` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '素材标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `knowledge_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '知识资料标识；参见本表关系/跨域引用约束',
  `point_id` VARCHAR(191) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '向量库点标识；检索分块元数据的业务字段',
  `start_ts` DOUBLE NULL DEFAULT NULL COMMENT '媒体分块开始时间；检索分块元数据的业务字段；单位秒，起止边界/非负约束必须验证',
  `end_ts` DOUBLE NULL DEFAULT NULL COMMENT '媒体分块结束时间；检索分块元数据的业务字段；单位秒，起止边界/非负约束必须验证',
  `text` LONGTEXT NULL COMMENT '分块文本；检索分块元数据的业务字段',
  `tags` JSON NOT NULL COMMENT '手工标签；检索分块元数据的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `asset_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '素材版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `source_revision` BIGINT UNSIGNED NOT NULL COMMENT '来源业务修订号；检索分块元数据的业务字段',
  `index_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '文本或视觉索引版本标识；参见本表关系/跨域引用约束',
  `embedding_model_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '检索向量模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `tokenizer_version` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '分词器版本；检索分块元数据的业务字段',
  `chunk_hash` BINARY(32) NOT NULL COMMENT 'SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`chunk_id`),
  UNIQUE KEY `uk_chunk_b9cf5d9` (`tenant_id`, `chunk_id`),
  KEY `idx_chunk_ed7860e` (`tenant_id`, `library_id`, `created_at`, `chunk_id`),
  KEY `idx_chunk_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_chunk_5574946` (`tenant_id`, `asset_uid`, `asset_version_id`),
  KEY `idx_chunk_5d1497d` (`tenant_id`, `library_id`, `knowledge_id`),
  KEY `idx_chunk_30ea7da` (`tenant_id`, `index_version_id`),
  UNIQUE KEY `uk_chunk_56717a0` (`tenant_id`, `index_version_id`, `point_id`),
  KEY `idx_chunk_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_chunk_rel031` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_chunk_rel196` FOREIGN KEY (`tenant_id`, `library_id`, `knowledge_id`) REFERENCES `asset_knowledge` (`tenant_id`, `library_id`, `knowledge_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_chunk_rel197` FOREIGN KEY (`tenant_id`, `index_version_id`) REFERENCES `asset_index_version` (`tenant_id`, `index_version_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_chunk_rel328` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-036 sparkrise.asset_stage_cache（摄入阶段缓存）
--   按素材版本/阶段/输入hash/模型版本复用结果。
CREATE TABLE IF NOT EXISTS `asset_stage_cache` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `asset_uid` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `stage` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '解析或模型阶段编码；具体允许值见本行枚举规则',
  `stage_version` VARCHAR(512) NOT NULL COMMENT '阶段实现版本；摄入阶段缓存的业务字段',
  `output_json` JSON NOT NULL COMMENT '阶段结构化结果；摄入阶段缓存的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC精确到微秒；原时区另列保存',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `cache_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '摄入阶段缓存主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `asset_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `input_hash` BINARY(32) NOT NULL COMMENT '规范输入SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `output_ref` VARCHAR(1024) NULL DEFAULT NULL COMMENT '结果对象或受控记录引用；摄入阶段缓存的业务字段',
  `model_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT 'AI目录模型版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `prompt_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '提示词版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `status` VARCHAR(16) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`cache_id`),
  UNIQUE KEY `uk_stage_cache_39ea88d` (`tenant_id`, `cache_id`),
  KEY `idx_stage_cache_c8f132a` (`tenant_id`, `library_id`, `created_at`, `cache_id`),
  KEY `idx_stage_cache_2693a13` (`tenant_id`, `library_id`),
  KEY `idx_stage_cache_5574946` (`tenant_id`, `asset_uid`, `asset_version_id`),
  UNIQUE KEY `uk_stage_cache_a8d851c` (`tenant_id`, `asset_version_id`, `stage`, `stage_version`, `input_hash`),
  KEY `idx_stage_cache_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_asset_stage_cache_rel028` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT,
  CONSTRAINT `fk_asset_stage_cache_rel327` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-037 sparkrise.plan_content_item（日历内容条目）
--   排期、类型和当前/已确认脚本版本指针。
CREATE TABLE IF NOT EXISTS `plan_content_item` (
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `content_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '日历内容条目主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `plan_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '营销规划标识；参见本表关系/跨域引用约束',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '素材库/界面项目标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `schedule_date` DATE NOT NULL COMMENT '日历排期日期；日历内容条目的业务字段',
  `content_type` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'other' COMMENT '日历内容类型；具体允许值见本行枚举规则',
  `title` VARCHAR(255) NULL DEFAULT '' COMMENT '标题；日历内容条目的业务字段',
  `status` VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL DEFAULT 'draft' COMMENT '规划条目自身状态；不保存跨域11态作为第二份可写真值',
  `created_at` DATETIME(6) NOT NULL COMMENT '创建时间，UTC精确到微秒；原时区另列保存',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC精确到微秒；原时区另列保存',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `current_script_revision_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '当前脚本修订标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `confirmed_script_revision_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '当前已确认脚本修订标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `confirmed_hash` BINARY(32) NULL DEFAULT NULL COMMENT 'SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `requires_reconfirmation` TINYINT(1) NOT NULL COMMENT '是否需要重新确认；日历内容条目的业务字段',
  `deleted_at` DATETIME(6) NULL DEFAULT NULL COMMENT '软删除时间，UTC精确到微秒；原时区另列保存',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`content_id`),
  UNIQUE KEY `uk_content_item_6650e32` (`tenant_id`, `content_id`),
  KEY `idx_content_item_f60ba06` (`tenant_id`, `library_id`, `created_at`, `content_id`),
  KEY `idx_content_item_28cf6fd` (`tenant_id`, `library_id`, `plan_id`),
  UNIQUE KEY `uk_content_item_b946a0b` (`tenant_id`, `library_id`, `content_id`),
  KEY `idx_content_item_ffa4973` (`tenant_id`, `content_id`, `current_script_revision_id`),
  KEY `idx_content_item_7a19db5` (`tenant_id`, `content_id`, `confirmed_script_revision_id`),
  KEY `idx_content_item_922354d` (`tenant_id`, `library_id`, `business_node_id`),
  CONSTRAINT `fk_plan_content_item_rel217` FOREIGN KEY (`tenant_id`, `library_id`, `plan_id`) REFERENCES `plan_plan` (`tenant_id`, `library_id`, `plan_id`) ON DELETE RESTRICT ON UPDATE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- DBT-039 sparkrise.plan_script_revision（脚本不可变修订）
--   标题、脚本/分镜和确认hash的历史快照。
CREATE TABLE IF NOT EXISTS `plan_script_revision` (
  `script_revision_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '脚本不可变修订主键；由应用生成稳定不透明ID，禁止复用显示名称',
  `tenant_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属租户，来自可信服务上下文，不能用客户端自报值绕过授权',
  `workspace_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属工作空间；跨域逻辑引用sparkrise.account_workspace',
  `library_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '所属素材库/界面项目；跨域逻辑引用sparkrise.asset_library',
  `content_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '规划域日历内容条目标识，不是成片ID；跨服务时为逻辑引用',
  `version_no` BIGINT UNSIGNED NOT NULL COMMENT '业务版本序号；脚本不可变修订的业务字段',
  `title` VARCHAR(512) NOT NULL COMMENT '标题；脚本不可变修订的业务字段',
  `script` LONGTEXT NOT NULL COMMENT '脚本文本；脚本不可变修订的业务字段',
  `storyboard` JSON NOT NULL COMMENT '结构化分镜列表；脚本不可变修订的业务字段；以版本化JSON schema验证，不可执行代码，不含密钥或签名URL',
  `bgm_suggestion` VARCHAR(1024) NULL DEFAULT NULL COMMENT '背景音乐建议；脚本不可变修订的业务字段',
  `cover_suggestion` VARCHAR(1024) NULL DEFAULT NULL COMMENT '封面建议；脚本不可变修订的业务字段',
  `input_hash` BINARY(32) NOT NULL COMMENT '规范输入SHA256；SHA256二进制32字节，规范化/脱敏规则随schema版本固定，禁止存原敏感内容',
  `source_service` VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '来源业务拥有模块的规范编码，必须来自认证事件信封而非用户字段',
  `source_version_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '来源不可变版本标识；来源/约束见本表关系项，从明确的授权上下文取得',
  `confirmed_by` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NULL DEFAULT NULL COMMENT '确认人账号标识；脚本不可变修订的业务字段',
  `confirmed_at` DATETIME(6) NULL DEFAULT NULL COMMENT '人工确认时间；脚本不可变修订的业务字段',
  `status` VARCHAR(16) NOT NULL COMMENT '本表受控业务状态；具体允许值见本行枚举规则',
  `created_at` DATETIME(6) NOT NULL COMMENT '记录创建时间，UTC，由受控服务写入',
  `updated_at` DATETIME(6) NOT NULL COMMENT '最近修改时间，UTC；不可变记录保持创建时值',
  `revision` BIGINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '行修订号；条件更新时比较旧值并递增，不等于业务历史版本号',
  `business_node_id` VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin NOT NULL COMMENT '本记录资源归属/查询范围的稳定业务节点ID；不由公司/品牌名称或固定层数推断',
  PRIMARY KEY (`script_revision_id`),
  UNIQUE KEY `uk_script_revision_92076d6` (`tenant_id`, `script_revision_id`),
  KEY `idx_script_revision_0e97736` (`tenant_id`, `library_id`, `created_at`, `script_revision_id`),
  UNIQUE KEY `uk_script_revision_38095cf` (`tenant_id`, `content_id`, `version_no`),
  KEY `idx_script_revision_d886fe1` (`tenant_id`, `content_id`, `status`),
  KEY `idx_script_revision_b946a0b` (`tenant_id`, `library_id`, `content_id`),
  UNIQUE KEY `uk_script_revision_e4d7b50` (`tenant_id`, `content_id`, `script_revision_id`),
  KEY `idx_script_revision_922354d` (`tenant_id`, `library_id`, `business_node_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
-- ============================================================
-- 后置外键（打破循环依赖）
--
-- 以下表之间存在循环引用，MySQL 无法在 CREATE TABLE 内声明这些 FK，
-- 因此改为建表完成后再 ALTER TABLE 添加。约束语义完全相同
-- （同样 ON DELETE RESTRICT ON UPDATE RESTRICT）。
-- ============================================================

ALTER TABLE `asset_asset_version` ADD CONSTRAINT `fk_asset_asset_version_rel190` FOREIGN KEY (`tenant_id`, `library_id`, `asset_id`) REFERENCES `asset_asset` (`tenant_id`, `library_id`, `asset_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;
ALTER TABLE `asset_asset` ADD CONSTRAINT `fk_asset_asset_rel191` FOREIGN KEY (`tenant_id`, `asset_id`, `current_version_id`) REFERENCES `asset_asset_version` (`tenant_id`, `asset_id`, `version_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;
ALTER TABLE `asset_stage_cache` ADD CONSTRAINT `fk_asset_stage_cache_rel194` FOREIGN KEY (`tenant_id`, `asset_uid`, `asset_version_id`) REFERENCES `asset_asset_version` (`tenant_id`, `asset_id`, `version_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;
ALTER TABLE `asset_chunk` ADD CONSTRAINT `fk_asset_chunk_rel195` FOREIGN KEY (`tenant_id`, `asset_uid`, `asset_version_id`) REFERENCES `asset_asset_version` (`tenant_id`, `asset_id`, `version_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;
ALTER TABLE `asset_asset_license` ADD CONSTRAINT `fk_asset_asset_license_rel214` FOREIGN KEY (`tenant_id`, `workspace_id`, `asset_version_id`) REFERENCES `asset_asset_version` (`tenant_id`, `workspace_id`, `version_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;
ALTER TABLE `plan_script_revision` ADD CONSTRAINT `fk_plan_script_revision_rel218` FOREIGN KEY (`tenant_id`, `library_id`, `content_id`) REFERENCES `plan_content_item` (`tenant_id`, `library_id`, `content_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;
ALTER TABLE `plan_content_item` ADD CONSTRAINT `fk_plan_content_item_rel219` FOREIGN KEY (`tenant_id`, `content_id`, `current_script_revision_id`) REFERENCES `plan_script_revision` (`tenant_id`, `content_id`, `script_revision_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;
ALTER TABLE `plan_content_item` ADD CONSTRAINT `fk_plan_content_item_rel220` FOREIGN KEY (`tenant_id`, `content_id`, `confirmed_script_revision_id`) REFERENCES `plan_script_revision` (`tenant_id`, `content_id`, `script_revision_id`) ON DELETE RESTRICT ON UPDATE RESTRICT;
-- ============================================================
-- 跨批外键（本批未声明，需在父表所在批建完后补加）
--
-- 原因：CREATE TABLE 时父表必须已存在，跨批会报
--   ERROR 1824 Failed to open the referenced table
-- 处理：等全部批次建完后，由 tools/schema/gen_ddl.py --finalize
--       生成统一的补加脚本，或由迁移工具按批次顺序自动处理。
-- ============================================================

--   fk_asset_knowledge_rel284: asset_knowledge.tenant_id, workflow_run_id -> sparkrise.asset_workflow_run.tenant_id, run_id
--   fk_plan_plan_rel286: plan_plan.tenant_id, workflow_run_id -> sparkrise.plan_workflow_run.tenant_id, run_id
