-- SparkRise v2 · 表级权限：sr_w_bc
--
-- ⚠️ 本文件由 backend/tools/db_permissions/gen_grants.py 生成，请勿手改。
--
-- 依据：
--   - 24 §15.1：每 workload 只访问自己需要的表
--   - 25 §25：逐表逐列授权，不做全库 CRUD 后再收紧
--   - 43 §4.2：按实际 inventory 下发
--
-- **不授**：CREATE/ALTER/DROP（属 sr_migrate）、GRANT OPTION、FILE、SUPER
-- 表数：121 / 195

SET NAMES utf8mb4;
USE `sparkrise`;

-- 先撤销既有表级权限，保证幂等重跑。
-- 注意：MySQL 的 REVOKE 在「本来就没这个权限」时会报
--   ERROR 1141 There is no such grant defined for user ...
-- 这会中断整个脚本。因此用 DO 块 + 条件判断包起来。
SET @has := (SELECT COUNT(*) FROM information_schema.table_privileges
              WHERE table_schema='sparkrise' AND grantee="'sr_w_bc'@'%'");
SET @sql := IF(@has > 0,
  "REVOKE ALL PRIVILEGES ON `sparkrise`.* FROM 'sr_w_bc'@'%'",
  "SELECT 1");
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- ---- account ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_points_account` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_points_reservation` TO 'sr_w_bc'@'%';

-- ---- asset ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_ai_label_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_alert_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_artifact` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_asset` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_asset_license` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_asset_reference` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_asset_version` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_audit_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_avatar` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_brand_profile` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_business_hierarchy` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_business_node` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_business_node_closure` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_bv_brand_binding` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_bv_source` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_category` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_chunk` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_company_profile` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_configuration_binding` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_configuration_version` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_custom_field_def` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_custom_field_value` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_dead_letter` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_export_file` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_export_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_hierarchy_change` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_hierarchy_schema` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_idempotency_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_inbox_receipt` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_index_sync_task` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_index_version` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_knowledge` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_library` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_migration_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_model_access_policy` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_object_location` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_object_manifest` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_object_transfer` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_outbox_event` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_parse_task` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_product_profile` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_stage_cache` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_approval` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_attempt` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_event` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_run` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_step` TO 'sr_w_bc'@'%';

-- ---- insight ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_alert_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_audit_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_configuration_binding` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_configuration_version` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_data_import` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_dead_letter` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_event` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_idempotency_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_import_row_error` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_inbox_receipt` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_iteration_suggestion` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_market_budget` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_market_call` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_market_evidence` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_market_query` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_metric_observation` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_outbox_event` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_report` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_sync_task` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_approval` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_attempt` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_event` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_run` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_step` TO 'sr_w_bc'@'%';

-- ---- plan ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_alert_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_audit_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_configuration_binding` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_configuration_version` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_content_item` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_dead_letter` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_idempotency_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_inbox_receipt` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_outbox_event` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_plan` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_script_revision` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_approval` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_attempt` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_event` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_run` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_step` TO 'sr_w_bc'@'%';

-- ---- production ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_alert_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_audit_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_configuration_binding` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_configuration_version` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_dead_letter` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_edit_version` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_generate_task` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_idempotency_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_inbox_receipt` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_outbox_event` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_regen_shot` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_approval` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_attempt` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_event` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_run` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_step` TO 'sr_w_bc'@'%';

-- ---- viral ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_alert_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_audit_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_configuration_binding` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_configuration_version` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_dead_letter` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_idempotency_record` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_inbox_receipt` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_outbox_event` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_viral` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_viral_version` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_viral_video` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_approval` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_attempt` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_event` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_run` TO 'sr_w_bc'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_step` TO 'sr_w_bc'@'%';

FLUSH PRIVILEGES;
