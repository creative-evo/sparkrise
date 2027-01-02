-- SparkRise v2 · 表级权限：sr_w_ip
--
-- ⚠️ 本文件由 backend/tools/db_permissions/gen_grants.py 生成，请勿手改。
--
-- 依据：
--   - 24 §15.1：每 workload 只访问自己需要的表
--   - 25 §25：逐表逐列授权，不做全库 CRUD 后再收紧
--   - 43 §4.2：按实际 inventory 下发
--
-- **不授**：CREATE/ALTER/DROP（属 sr_migrate）、GRANT OPTION、FILE、SUPER
-- 表数：20 / 195

SET NAMES utf8mb4;
USE `sparkrise`;

-- 先撤销既有表级权限，保证幂等重跑。
-- 注意：MySQL 的 REVOKE 在「本来就没这个权限」时会报
--   ERROR 1141 There is no such grant defined for user ...
-- 这会中断整个脚本。因此用 DO 块 + 条件判断包起来。
SET @has := (SELECT COUNT(*) FROM information_schema.table_privileges
              WHERE table_schema='sparkrise' AND grantee="'sr_w_ip'@'%'");
SET @sql := IF(@has > 0,
  "REVOKE ALL PRIVILEGES ON `sparkrise`.* FROM 'sr_w_ip'@'%'",
  "SELECT 1");
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- ---- account ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_points_account` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_points_reservation` TO 'sr_w_ip'@'%';

-- ---- ai ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_alert_record` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_budget_account` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_budget_reservation` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_bv_operation` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_bv_subscription` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_configuration_binding` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_configuration_version` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_dead_letter` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_idempotency_record` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_inbox_receipt` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_model_version` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_outbox_event` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_prompt_version` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_provider_account` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_provider_call` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_provider_callback` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_provider_cost_entry` TO 'sr_w_ip'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`ai_workflow_definition` TO 'sr_w_ip'@'%';

FLUSH PRIVILEGES;
