-- SparkRise v2 · 表级权限：sr_w_ic
--
-- ⚠️ 本文件由 backend/tools/db_permissions/gen_grants.py 生成，请勿手改。
--
-- 依据：
--   - 24 §15.1：每 workload 只访问自己需要的表
--   - 25 §25：逐表逐列授权，不做全库 CRUD 后再收紧
--   - 43 §4.2：按实际 inventory 下发
--
-- **不授**：CREATE/ALTER/DROP（属 sr_migrate）、GRANT OPTION、FILE、SUPER
-- 表数：18 / 195

SET NAMES utf8mb4;
USE `sparkrise`;

-- 先撤销既有表级权限，保证幂等重跑。
-- 注意：MySQL 的 REVOKE 在「本来就没这个权限」时会报
--   ERROR 1141 There is no such grant defined for user ...
-- 这会中断整个脚本。因此用 DO 块 + 条件判断包起来。
SET @has := (SELECT COUNT(*) FROM information_schema.table_privileges
              WHERE table_schema='sparkrise' AND grantee="'sr_w_ic'@'%'");
SET @sql := IF(@has > 0,
  "REVOKE ALL PRIVILEGES ON `sparkrise`.* FROM 'sr_w_ic'@'%'",
  "SELECT 1");
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- ---- account ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_points_account` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`account_points_reservation` TO 'sr_w_ic'@'%';

-- ---- conversation ----
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_alert_record` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_audit_record` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_configuration_binding` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_configuration_version` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_conversation` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_conversation_message` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_conversation_turn` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_dead_letter` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_idempotency_record` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_inbox_receipt` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_outbox_event` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_approval` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_attempt` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_event` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_run` TO 'sr_w_ic'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `sparkrise`.`conversation_workflow_step` TO 'sr_w_ic'@'%';

FLUSH PRIVILEGES;
