-- SparkRise v2 · 表级权限：sr_web
--
-- ⚠️ 本文件由 backend/tools/db_permissions/gen_grants.py 生成，请勿手改。
--
-- 依据：
--   - 24 §15.1：每 workload 只访问自己需要的表
--   - 25 §25：逐表逐列授权，不做全库 CRUD 后再收紧
--   - 43 §4.2：按实际 inventory 下发
--
-- **不授**：CREATE/ALTER/DROP（属 sr_migrate）、GRANT OPTION、FILE、SUPER
-- 表数：195 / 195

SET NAMES utf8mb4;
USE `sparkrise`;

-- 先撤销既有表级权限，保证幂等重跑。
-- 注意：MySQL 的 REVOKE 在「本来就没这个权限」时会报
--   ERROR 1141 There is no such grant defined for user ...
-- 这会中断整个脚本。因此用 DO 块 + 条件判断包起来。
SET @has := (SELECT COUNT(*) FROM information_schema.table_privileges
              WHERE table_schema='sparkrise' AND grantee="'sr_web'@'%'");
SET @sql := IF(@has > 0,
  "REVOKE ALL PRIVILEGES ON `sparkrise`.* FROM 'sr_web'@'%'",
  "SELECT 1");
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- ---- account ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_account` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_admin_operation` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_alert_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_billing_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_business_policy` TO 'sr_web'@'%';
GRANT SELECT, INSERT ON `sparkrise`.`account_cash_entry` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_configuration_binding` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_configuration_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_customer_invitation` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_dead_letter` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_idempotency_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_inbox_receipt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_membership` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_membership_scope` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_notification` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_outbox_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_platform_operator` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_points_account` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_points_reservation` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_recharge_order` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_role_capability` TO 'sr_web'@'%';
GRANT SELECT, INSERT ON `sparkrise`.`account_security_audit` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_tenant` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_token_revocation` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_workspace` TO 'sr_web'@'%';

-- ---- ai ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_alert_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_budget_account` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_budget_reservation` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_bv_operation` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_bv_subscription` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_configuration_binding` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_configuration_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_dead_letter` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_idempotency_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_inbox_receipt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_model_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_outbox_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_prompt_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_provider_account` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_provider_call` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_provider_callback` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_provider_cost_entry` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_workflow_definition` TO 'sr_web'@'%';

-- ---- asset ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_ai_label_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_alert_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_artifact` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_asset` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_asset_license` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_asset_reference` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_asset_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_audit_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_avatar` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_brand_profile` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_business_hierarchy` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_business_node` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_business_node_closure` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_bv_brand_binding` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_bv_source` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_category` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_chunk` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_company_profile` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_configuration_binding` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_configuration_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_custom_field_def` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_custom_field_value` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_dead_letter` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_export_file` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_export_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_hierarchy_change` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_hierarchy_schema` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_idempotency_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_inbox_receipt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_index_sync_task` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_index_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_knowledge` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_library` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_migration_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_model_access_policy` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_object_location` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_object_manifest` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_object_transfer` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_outbox_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_parse_task` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_product_profile` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_stage_cache` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_approval` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_attempt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_run` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_step` TO 'sr_web'@'%';

-- ---- conversation ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_alert_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_audit_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_configuration_binding` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_configuration_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_conversation` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_conversation_message` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_conversation_turn` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_dead_letter` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_idempotency_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_inbox_receipt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_outbox_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_approval` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_attempt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_run` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_step` TO 'sr_web'@'%';

-- ---- distribution ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_alert_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_audit_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_configuration_binding` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_configuration_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_credential_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_dead_letter` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_idempotency_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_inbox_receipt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_outbox_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_platform_account` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_publish_receipt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_publish_task` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_workflow_approval` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_workflow_attempt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_workflow_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_workflow_run` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_workflow_step` TO 'sr_web'@'%';

-- ---- insight ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_alert_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_audit_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_configuration_binding` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_configuration_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_data_import` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_dead_letter` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_idempotency_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_import_row_error` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_inbox_receipt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_iteration_suggestion` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_market_budget` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_market_call` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_market_evidence` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_market_query` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_metric_observation` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_outbox_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_report` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_sync_task` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_approval` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_attempt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_run` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_step` TO 'sr_web'@'%';

-- ---- plan ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_alert_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_audit_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_configuration_binding` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_configuration_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_content_item` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_dead_letter` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_idempotency_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_inbox_receipt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_outbox_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_plan` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_script_revision` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_approval` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_attempt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_run` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_step` TO 'sr_web'@'%';

-- ---- production ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_alert_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_audit_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_configuration_binding` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_configuration_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_dead_letter` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_edit_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_generate_task` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_idempotency_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_inbox_receipt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_outbox_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_regen_shot` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_approval` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_attempt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_run` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_step` TO 'sr_web'@'%';

-- ---- viral ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_alert_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_audit_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_configuration_binding` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_configuration_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_dead_letter` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_idempotency_record` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_inbox_receipt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_outbox_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_viral` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_viral_version` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_viral_video` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_approval` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_attempt` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_event` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_run` TO 'sr_web'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_step` TO 'sr_web'@'%';

FLUSH PRIVILEGES;
