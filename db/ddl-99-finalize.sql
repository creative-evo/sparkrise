-- SparkRise v2 · 跨批外键统一补加（finalize）
--
-- ⚠️ 本文件由 tools/schema/gen_ddl.py --finalize 生成，请勿手改。
--
-- 跨批 FK 共 38 条。这些 FK 的子表与父表分属不同批次，
-- 在单批 DDL 内无法声明（父表尚未创建）。必须在**全部批次建完后**执行本脚本。
--
-- 幂等：执行前先用 information_schema 判断约束是否存在，可安全重跑。

SET NAMES utf8mb4;
USE `sparkrise`;

-- fk_account_billing_record_rel008: account_billing_record(DB-03) -> account_tenant(DB-01)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'account_billing_record' AND constraint_name = 'fk_account_billing_record_rel008');
SET @sql := IF(@exists = 0, 'ALTER TABLE `account_billing_record` ADD CONSTRAINT `fk_account_billing_record_rel008` FOREIGN KEY (`tenant_id`) REFERENCES `account_tenant` (`tenant_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_account_billing_record_rel009: account_billing_record(DB-03) -> account_workspace(DB-01)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'account_billing_record' AND constraint_name = 'fk_account_billing_record_rel009');
SET @sql := IF(@exists = 0, 'ALTER TABLE `account_billing_record` ADD CONSTRAINT `fk_account_billing_record_rel009` FOREIGN KEY (`tenant_id`, `workspace_id`) REFERENCES `account_workspace` (`tenant_id`, `workspace_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_parse_task_rel025: asset_parse_task(DB-03) -> asset_library(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_parse_task' AND constraint_name = 'fk_asset_parse_task_rel025');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_parse_task` ADD CONSTRAINT `fk_asset_parse_task_rel025` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_artifact_rel040: asset_artifact(DB-03) -> asset_library(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_artifact' AND constraint_name = 'fk_asset_artifact_rel040');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_artifact` ADD CONSTRAINT `fk_asset_artifact_rel040` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_export_file_rel052: asset_export_file(DB-03) -> asset_library(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_export_file' AND constraint_name = 'fk_asset_export_file_rel052');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_export_file` ADD CONSTRAINT `fk_asset_export_file_rel052` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_export_record_rel055: asset_export_record(DB-03) -> asset_library(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_export_record' AND constraint_name = 'fk_asset_export_record_rel055');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_export_record` ADD CONSTRAINT `fk_asset_export_record_rel055` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_ai_label_record_rel073: asset_ai_label_record(DB-03) -> asset_library(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_ai_label_record' AND constraint_name = 'fk_asset_ai_label_record_rel073');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_ai_label_record` ADD CONSTRAINT `fk_asset_ai_label_record_rel073` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_account_points_reservation_rel109: account_points_reservation(DB-03) -> account_tenant(DB-01)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'account_points_reservation' AND constraint_name = 'fk_account_points_reservation_rel109');
SET @sql := IF(@exists = 0, 'ALTER TABLE `account_points_reservation` ADD CONSTRAINT `fk_account_points_reservation_rel109` FOREIGN KEY (`tenant_id`) REFERENCES `account_tenant` (`tenant_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_asset_reference_rel137: asset_asset_reference(DB-03) -> asset_library(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_asset_reference' AND constraint_name = 'fk_asset_asset_reference_rel137');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_asset_reference` ADD CONSTRAINT `fk_asset_asset_reference_rel137` FOREIGN KEY (`tenant_id`, `library_id`) REFERENCES `asset_library` (`tenant_id`, `library_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_account_billing_record_rel180: account_billing_record(DB-03) -> account_account(DB-01)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'account_billing_record' AND constraint_name = 'fk_account_billing_record_rel180');
SET @sql := IF(@exists = 0, 'ALTER TABLE `account_billing_record` ADD CONSTRAINT `fk_account_billing_record_rel180` FOREIGN KEY (`actor_account_id`) REFERENCES `account_account` (`account_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_account_points_reservation_rel181: account_points_reservation(DB-03) -> account_points_account(DB-01)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'account_points_reservation' AND constraint_name = 'fk_account_points_reservation_rel181');
SET @sql := IF(@exists = 0, 'ALTER TABLE `account_points_reservation` ADD CONSTRAINT `fk_account_points_reservation_rel181` FOREIGN KEY (`tenant_id`, `points_account_id`) REFERENCES `account_points_account` (`tenant_id`, `points_account_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_account_billing_record_rel182: account_billing_record(DB-03) -> account_points_account(DB-01)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'account_billing_record' AND constraint_name = 'fk_account_billing_record_rel182');
SET @sql := IF(@exists = 0, 'ALTER TABLE `account_billing_record` ADD CONSTRAINT `fk_account_billing_record_rel182` FOREIGN KEY (`tenant_id`, `points_account_id`) REFERENCES `account_points_account` (`tenant_id`, `points_account_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_account_billing_record_rel185: account_billing_record(DB-03) -> account_business_policy(DB-01)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'account_billing_record' AND constraint_name = 'fk_account_billing_record_rel185');
SET @sql := IF(@exists = 0, 'ALTER TABLE `account_billing_record` ADD CONSTRAINT `fk_account_billing_record_rel185` FOREIGN KEY (`pricing_policy_id`) REFERENCES `account_business_policy` (`policy_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_parse_task_rel193: asset_parse_task(DB-03) -> asset_asset(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_parse_task' AND constraint_name = 'fk_asset_parse_task_rel193');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_parse_task` ADD CONSTRAINT `fk_asset_parse_task_rel193` FOREIGN KEY (`tenant_id`, `library_id`, `asset_id`) REFERENCES `asset_asset` (`tenant_id`, `library_id`, `asset_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_artifact_rel201: asset_artifact(DB-03) -> asset_object_manifest(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_artifact' AND constraint_name = 'fk_asset_artifact_rel201');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_artifact` ADD CONSTRAINT `fk_asset_artifact_rel201` FOREIGN KEY (`tenant_id`, `object_id`) REFERENCES `asset_object_manifest` (`tenant_id`, `object_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_artifact_rel202: asset_artifact(DB-03) -> asset_object_manifest(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_artifact' AND constraint_name = 'fk_asset_artifact_rel202');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_artifact` ADD CONSTRAINT `fk_asset_artifact_rel202` FOREIGN KEY (`tenant_id`, `cover_object_id`) REFERENCES `asset_object_manifest` (`tenant_id`, `object_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_export_file_rel203: asset_export_file(DB-03) -> asset_object_manifest(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_export_file' AND constraint_name = 'fk_asset_export_file_rel203');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_export_file` ADD CONSTRAINT `fk_asset_export_file_rel203` FOREIGN KEY (`tenant_id`, `object_id`) REFERENCES `asset_object_manifest` (`tenant_id`, `object_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_ai_label_record_rel204: asset_ai_label_record(DB-03) -> asset_object_manifest(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_ai_label_record' AND constraint_name = 'fk_asset_ai_label_record_rel204');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_ai_label_record` ADD CONSTRAINT `fk_asset_ai_label_record_rel204` FOREIGN KEY (`tenant_id`, `evidence_object_id`) REFERENCES `asset_object_manifest` (`tenant_id`, `object_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_asset_reference_rel215: asset_asset_reference(DB-03) -> asset_asset_version(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_asset_reference' AND constraint_name = 'fk_asset_asset_reference_rel215');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_asset_reference` ADD CONSTRAINT `fk_asset_asset_reference_rel215` FOREIGN KEY (`tenant_id`, `source_version_id`) REFERENCES `asset_asset_version` (`tenant_id`, `version_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_knowledge_rel284: asset_knowledge(DB-02) -> asset_workflow_run(DB-03)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_knowledge' AND constraint_name = 'fk_asset_knowledge_rel284');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_knowledge` ADD CONSTRAINT `fk_asset_knowledge_rel284` FOREIGN KEY (`tenant_id`, `workflow_run_id`) REFERENCES `asset_workflow_run` (`tenant_id`, `run_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_plan_plan_rel286: plan_plan(DB-02) -> plan_workflow_run(DB-03)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'plan_plan' AND constraint_name = 'fk_plan_plan_rel286');
SET @sql := IF(@exists = 0, 'ALTER TABLE `plan_plan` ADD CONSTRAINT `fk_plan_plan_rel286` FOREIGN KEY (`tenant_id`, `workflow_run_id`) REFERENCES `plan_workflow_run` (`tenant_id`, `run_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_distribution_publish_task_rel290: distribution_publish_task(DB-04) -> distribution_workflow_run(DB-03)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'distribution_publish_task' AND constraint_name = 'fk_distribution_publish_task_rel290');
SET @sql := IF(@exists = 0, 'ALTER TABLE `distribution_publish_task` ADD CONSTRAINT `fk_distribution_publish_task_rel290` FOREIGN KEY (`tenant_id`, `workflow_run_id`) REFERENCES `distribution_workflow_run` (`tenant_id`, `run_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_insight_data_import_rel291: insight_data_import(DB-04) -> insight_workflow_run(DB-03)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'insight_data_import' AND constraint_name = 'fk_insight_data_import_rel291');
SET @sql := IF(@exists = 0, 'ALTER TABLE `insight_data_import` ADD CONSTRAINT `fk_insight_data_import_rel291` FOREIGN KEY (`tenant_id`, `workflow_run_id`) REFERENCES `insight_workflow_run` (`tenant_id`, `run_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_insight_sync_task_rel292: insight_sync_task(DB-04) -> insight_workflow_run(DB-03)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'insight_sync_task' AND constraint_name = 'fk_insight_sync_task_rel292');
SET @sql := IF(@exists = 0, 'ALTER TABLE `insight_sync_task` ADD CONSTRAINT `fk_insight_sync_task_rel292` FOREIGN KEY (`tenant_id`, `workflow_run_id`) REFERENCES `insight_workflow_run` (`tenant_id`, `run_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_insight_report_rel293: insight_report(DB-04) -> insight_workflow_run(DB-03)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'insight_report' AND constraint_name = 'fk_insight_report_rel293');
SET @sql := IF(@exists = 0, 'ALTER TABLE `insight_report` ADD CONSTRAINT `fk_insight_report_rel293` FOREIGN KEY (`tenant_id`, `workflow_run_id`) REFERENCES `insight_workflow_run` (`tenant_id`, `run_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_viral_viral_rel294: viral_viral(DB-04) -> viral_workflow_run(DB-03)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'viral_viral' AND constraint_name = 'fk_viral_viral_rel294');
SET @sql := IF(@exists = 0, 'ALTER TABLE `viral_viral` ADD CONSTRAINT `fk_viral_viral_rel294` FOREIGN KEY (`tenant_id`, `workflow_run_id`) REFERENCES `viral_workflow_run` (`tenant_id`, `run_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_parse_task_rel301: asset_parse_task(DB-03) -> asset_asset_version(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_parse_task' AND constraint_name = 'fk_asset_parse_task_rel301');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_parse_task` ADD CONSTRAINT `fk_asset_parse_task_rel301` FOREIGN KEY (`tenant_id`, `asset_id`, `asset_version_id`) REFERENCES `asset_asset_version` (`tenant_id`, `asset_id`, `version_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_parse_task_rel326: asset_parse_task(DB-03) -> asset_business_node(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_parse_task' AND constraint_name = 'fk_asset_parse_task_rel326');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_parse_task` ADD CONSTRAINT `fk_asset_parse_task_rel326` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_artifact_rel331: asset_artifact(DB-03) -> asset_business_node(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_artifact' AND constraint_name = 'fk_asset_artifact_rel331');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_artifact` ADD CONSTRAINT `fk_asset_artifact_rel331` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_export_file_rel335: asset_export_file(DB-03) -> asset_business_node(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_export_file' AND constraint_name = 'fk_asset_export_file_rel335');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_export_file` ADD CONSTRAINT `fk_asset_export_file_rel335` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_export_record_rel336: asset_export_record(DB-03) -> asset_business_node(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_export_record' AND constraint_name = 'fk_asset_export_record_rel336');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_export_record` ADD CONSTRAINT `fk_asset_export_record_rel336` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_ai_label_record_rel342: asset_ai_label_record(DB-03) -> asset_business_node(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_ai_label_record' AND constraint_name = 'fk_asset_ai_label_record_rel342');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_ai_label_record` ADD CONSTRAINT `fk_asset_ai_label_record_rel342` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_asset_asset_reference_rel360: asset_asset_reference(DB-03) -> asset_business_node(DB-02)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'asset_asset_reference' AND constraint_name = 'fk_asset_asset_reference_rel360');
SET @sql := IF(@exists = 0, 'ALTER TABLE `asset_asset_reference` ADD CONSTRAINT `fk_asset_asset_reference_rel360` FOREIGN KEY (`tenant_id`, `library_id`, `business_node_id`) REFERENCES `asset_business_node` (`tenant_id`, `library_id`, `node_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_account_billing_record_rel382: account_billing_record(DB-03) -> account_admin_operation(DB-01)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'account_billing_record' AND constraint_name = 'fk_account_billing_record_rel382');
SET @sql := IF(@exists = 0, 'ALTER TABLE `account_billing_record` ADD CONSTRAINT `fk_account_billing_record_rel382` FOREIGN KEY (`admin_operation_id`) REFERENCES `account_admin_operation` (`operation_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_account_billing_record_rel383: account_billing_record(DB-03) -> account_platform_operator(DB-01)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'account_billing_record' AND constraint_name = 'fk_account_billing_record_rel383');
SET @sql := IF(@exists = 0, 'ALTER TABLE `account_billing_record` ADD CONSTRAINT `fk_account_billing_record_rel383` FOREIGN KEY (`actor_operator_id`) REFERENCES `account_platform_operator` (`operator_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_conversation_conversation_turn_rel413: conversation_conversation_turn(DB-04) -> conversation_workflow_run(DB-03)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'conversation_conversation_turn' AND constraint_name = 'fk_conversation_conversation_turn_rel413');
SET @sql := IF(@exists = 0, 'ALTER TABLE `conversation_conversation_turn` ADD CONSTRAINT `fk_conversation_conversation_turn_rel413` FOREIGN KEY (`tenant_id`, `owner_account_id`, `conversation_id`, `run_id`) REFERENCES `conversation_workflow_run` (`tenant_id`, `private_account_id`, `conversation_id`, `run_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_account_recharge_order_rel423: account_recharge_order(DB-01) -> account_points_reservation(DB-03)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'account_recharge_order' AND constraint_name = 'fk_account_recharge_order_rel423');
SET @sql := IF(@exists = 0, 'ALTER TABLE `account_recharge_order` ADD CONSTRAINT `fk_account_recharge_order_rel423` FOREIGN KEY (`tenant_id`, `refund_reservation_id`) REFERENCES `account_points_reservation` (`tenant_id`, `reservation_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- fk_account_cash_entry_rel430: account_cash_entry(DB-01) -> account_billing_record(DB-03)
SET @exists := (SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = 'account_cash_entry' AND constraint_name = 'fk_account_cash_entry_rel430');
SET @sql := IF(@exists = 0, 'ALTER TABLE `account_cash_entry` ADD CONSTRAINT `fk_account_cash_entry_rel430` FOREIGN KEY (`tenant_id`, `billing_record_id`) REFERENCES `account_billing_record` (`tenant_id`, `bill_id`) ON DELETE RESTRICT ON UPDATE RESTRICT', 'SELECT 1');
PREPARE stmt FROM @sql;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;
