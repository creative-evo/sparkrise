-- SparkRise v2 · 表级权限：sr_control
--
-- ⚠️ 本文件由 backend/tools/db_permissions/gen_grants.py 生成，请勿手改。
--
-- 依据：
--   - 24 §15.1：每 workload 只访问自己需要的表
--   - 25 §25：逐表逐列授权，不做全库 CRUD 后再收紧
--   - 43 §4.2：按实际 inventory 下发
--
-- **不授**：CREATE/ALTER/DROP（属 sr_migrate）、GRANT OPTION、FILE、SUPER
-- 表数：85 / 189

SET NAMES utf8mb4;
USE `sparkrise`;

-- 先撤销既有表级权限，保证幂等重跑。
-- 注意：MySQL 的 REVOKE 在「本来就没这个权限」时会报
--   ERROR 1141 There is no such grant defined for user ...
-- 这会中断整个脚本。因此用 DO 块 + 条件判断包起来。
SET @has := (SELECT COUNT(*) FROM information_schema.table_privileges
              WHERE table_schema='sparkrise' AND grantee="'sr_control'@'%'");
SET @sql := IF(@has > 0,
  "REVOKE ALL PRIVILEGES ON `sparkrise`.* FROM 'sr_control'@'%'",
  "SELECT 1");
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- ---- account ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_alert_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_configuration_binding` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_configuration_version` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_dead_letter` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_idempotency_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_inbox_receipt` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_outbox_event` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_points_account` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_points_reservation` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_recharge_order` TO 'sr_control'@'%';

-- ---- ai ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_alert_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_budget_account` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_budget_reservation` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_configuration_binding` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_configuration_version` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_dead_letter` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_idempotency_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_inbox_receipt` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_outbox_event` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_provider_call` TO 'sr_control'@'%';

-- ---- asset ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_alert_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_configuration_binding` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_configuration_version` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_dead_letter` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_idempotency_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_inbox_receipt` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_index_sync_task` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_outbox_event` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_approval` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`asset_workflow_run` TO 'sr_control'@'%';

-- ---- conversation ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_alert_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_configuration_binding` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_configuration_version` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_conversation` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_dead_letter` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_idempotency_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_inbox_receipt` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_outbox_event` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_approval` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_run` TO 'sr_control'@'%';

-- ---- distribution ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_alert_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_configuration_binding` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_configuration_version` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_dead_letter` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_idempotency_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_inbox_receipt` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_outbox_event` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_workflow_approval` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`distribution_workflow_run` TO 'sr_control'@'%';

-- ---- insight ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_alert_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_configuration_binding` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_configuration_version` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_dead_letter` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_idempotency_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_inbox_receipt` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_outbox_event` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_approval` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`insight_workflow_run` TO 'sr_control'@'%';

-- ---- plan ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_alert_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_configuration_binding` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_configuration_version` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_dead_letter` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_idempotency_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_inbox_receipt` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_outbox_event` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_approval` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`plan_workflow_run` TO 'sr_control'@'%';

-- ---- production ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_alert_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_configuration_binding` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_configuration_version` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_dead_letter` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_idempotency_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_inbox_receipt` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_outbox_event` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_approval` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`production_workflow_run` TO 'sr_control'@'%';

-- ---- viral ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_alert_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_configuration_binding` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_configuration_version` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_dead_letter` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_idempotency_record` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_inbox_receipt` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_outbox_event` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_approval` TO 'sr_control'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`viral_workflow_run` TO 'sr_control'@'%';

FLUSH PRIVILEGES;
