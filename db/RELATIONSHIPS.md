# 表关系与数据流说明

日期：2027-01-01。返回[数据库入口](README.md)。本文件区分定义级关系与实际建库约束，不能把逻辑连线转成跨模块FK/JOIN。

## 1. 数量与语义

- 设计层449条关系定义：189个FK定义、260个LR定义。
- 按当前已激活模板展开：227个物理FK、618条逻辑引用；另有2条导入预留LR不启用。
- FK的227实例与五份SQL及[展开清单](schema/expanded_foreign_keys.json)逐项一致。所有物理FK在同一逻辑模块内。
- 箭头从子表指向被引用父表；N:1表示多个子记录可引用一条父记录，可选列NULL是否适用看逐表字段；它本身不保证每个父记录都有子记录，也不代表已获授权。
- 同库不等于共享事务：模块只读写自己的Repository/Session；跨模块通过授权port/固定版本与Outbox-Inbox、原命令回执、对账维持一致性。

## 2. 核心关系图

### 身份、点数与资金

实线为物理FK；虚线为LR。这里只展示下列节点之间已登记的关系，完整清单在后文。

```mermaid
flowchart LR
  account_account["account_account"]
  account_billing_record["account_billing_record"]
  account_cash_entry["account_cash_entry"]
  account_membership["account_membership"]
  account_points_account["account_points_account"]
  account_points_reservation["account_points_reservation"]
  account_recharge_order["account_recharge_order"]
  account_tenant["account_tenant"]
  account_workspace["account_workspace"]
  account_points_account -->|"FK REL-006"| account_tenant
  account_points_account -->|"FK REL-007"| account_workspace
  account_billing_record -->|"FK REL-008"| account_tenant
  account_billing_record -->|"FK REL-009"| account_workspace
  account_workspace -->|"FK REL-104"| account_tenant
  account_membership -->|"FK REL-105"| account_tenant
  account_points_reservation -->|"FK REL-109"| account_tenant
  account_membership -->|"FK REL-176"| account_account
  account_billing_record -->|"FK REL-180"| account_account
  account_points_reservation -->|"FK REL-181"| account_points_account
  account_billing_record -->|"FK REL-182"| account_points_account
  account_billing_record -->|"FK REL-183"| account_points_reservation
  account_billing_record -->|"FK REL-184"| account_billing_record
  account_recharge_order -->|"FK REL-416"| account_tenant
  account_recharge_order -->|"FK REL-417"| account_points_account
  account_recharge_order -->|"FK REL-418"| account_account
  account_recharge_order -->|"FK REL-420"| account_cash_entry
  account_recharge_order -->|"FK REL-421"| account_cash_entry
  account_recharge_order -->|"FK REL-422"| account_cash_entry
  account_recharge_order -->|"FK REL-423"| account_points_reservation
  account_cash_entry -->|"FK REL-425"| account_recharge_order
  account_cash_entry -->|"FK REL-429"| account_cash_entry
  account_cash_entry -->|"FK REL-430"| account_billing_record
```

### 素材库与可配置业务层级

实线为物理FK；虚线为LR。这里只展示下列节点之间已登记的关系，完整清单在后文。

```mermaid
flowchart LR
  asset_brand_profile["asset_brand_profile"]
  asset_business_hierarchy["asset_business_hierarchy"]
  asset_business_node["asset_business_node"]
  asset_business_node_closure["asset_business_node_closure"]
  asset_company_profile["asset_company_profile"]
  asset_hierarchy_schema["asset_hierarchy_schema"]
  asset_library["asset_library"]
  asset_product_profile["asset_product_profile"]
  asset_hierarchy_schema -->|"FK REL-303"| asset_library
  asset_business_hierarchy -->|"FK REL-304"| asset_library
  asset_business_node -->|"FK REL-305"| asset_library
  asset_business_node_closure -->|"FK REL-306"| asset_library
  asset_company_profile -->|"FK REL-308"| asset_library
  asset_product_profile -->|"FK REL-309"| asset_library
  asset_business_hierarchy -->|"FK REL-310"| asset_hierarchy_schema
  asset_business_node -->|"FK REL-311"| asset_business_node
  asset_business_node_closure -->|"FK REL-312"| asset_business_node
  asset_business_node_closure -->|"FK REL-313"| asset_business_node
  asset_company_profile -->|"FK REL-318"| asset_business_node
  asset_product_profile -->|"FK REL-319"| asset_business_node
  asset_brand_profile -->|"FK REL-320"| asset_business_node
```

### 规划、生产、发布和费用的逻辑连接

实线为物理FK；虚线为LR。这里只展示下列节点之间已登记的关系，完整清单在后文。

```mermaid
flowchart LR
  account_points_reservation["account_points_reservation"]
  ai_provider_call["ai_provider_call"]
  asset_artifact["asset_artifact"]
  distribution_platform_account["distribution_platform_account"]
  distribution_publish_task["distribution_publish_task"]
  plan_content_item["plan_content_item"]
  plan_plan["plan_plan"]
  plan_script_revision["plan_script_revision"]
  production_edit_version["production_edit_version"]
  production_generate_task["production_generate_task"]
  asset_artifact -.->|"LR REL-206"| plan_content_item
  asset_artifact -.->|"LR REL-207"| production_generate_task
  asset_artifact -.->|"LR REL-208"| production_edit_version
  plan_content_item -->|"FK REL-217"| plan_plan
  plan_script_revision -->|"FK REL-218"| plan_content_item
  plan_content_item -->|"FK REL-219"| plan_script_revision
  plan_content_item -->|"FK REL-220"| plan_script_revision
  production_edit_version -->|"FK REL-221"| production_generate_task
  production_edit_version -->|"FK REL-222"| production_edit_version
  production_generate_task -.->|"LR REL-224"| plan_script_revision
  production_generate_task -.->|"LR REL-225"| account_points_reservation
  production_generate_task -.->|"LR REL-226"| asset_artifact
  production_edit_version -.->|"LR REL-227"| asset_artifact
  distribution_publish_task -->|"FK REL-229"| distribution_platform_account
  distribution_publish_task -.->|"LR REL-230"| asset_artifact
  distribution_publish_task -.->|"LR REL-231"| plan_script_revision
```
## 3. 全部227个物理外键实例

安装位置既含CREATE内FK，也含同批延迟ALTER和finalize补齐；不要只统计CREATE语句中的FK。

| 约束名 / 关系ID | 子表与列 | 父表与列 | 安装文件 / 阶段 |
| --- | --- | --- | --- |
| `fk_account_admin_operation_rel373` / REL-373 | [account_admin_operation](dictionary/account.md#account_admin_operation).`requester_operator_id` | [account_platform_operator](dictionary/account.md#account_platform_operator).`operator_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_admin_operation_rel374` / REL-374 | [account_admin_operation](dictionary/account.md#account_admin_operation).`approver_operator_id` | [account_platform_operator](dictionary/account.md#account_platform_operator).`operator_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_billing_record_rel008` / REL-008 | [account_billing_record](dictionary/account.md#account_billing_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_account_billing_record_rel009` / REL-009 | [account_billing_record](dictionary/account.md#account_billing_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_account_billing_record_rel180` / REL-180 | [account_billing_record](dictionary/account.md#account_billing_record).`actor_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_account_billing_record_rel182` / REL-182 | [account_billing_record](dictionary/account.md#account_billing_record).`tenant_id, points_account_id` | [account_points_account](dictionary/account.md#account_points_account).`tenant_id, points_account_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_account_billing_record_rel183` / REL-183 | [account_billing_record](dictionary/account.md#account_billing_record).`tenant_id, reservation_id` | [account_points_reservation](dictionary/account.md#account_points_reservation).`tenant_id, reservation_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_account_billing_record_rel184` / REL-184 | [account_billing_record](dictionary/account.md#account_billing_record).`tenant_id, origin_bill_id` | [account_billing_record](dictionary/account.md#account_billing_record).`tenant_id, bill_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_account_billing_record_rel185` / REL-185 | [account_billing_record](dictionary/account.md#account_billing_record).`pricing_policy_id` | [account_business_policy](dictionary/account.md#account_business_policy).`policy_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_account_billing_record_rel382` / REL-382 | [account_billing_record](dictionary/account.md#account_billing_record).`admin_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_account_billing_record_rel383` / REL-383 | [account_billing_record](dictionary/account.md#account_billing_record).`actor_operator_id` | [account_platform_operator](dictionary/account.md#account_platform_operator).`operator_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_account_cash_entry_rel425` / REL-425 | [account_cash_entry](dictionary/account.md#account_cash_entry).`tenant_id, order_id` | [account_recharge_order](dictionary/account.md#account_recharge_order).`tenant_id, order_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 批内延迟ALTER |
| `fk_account_cash_entry_rel426` / REL-426 | [account_cash_entry](dictionary/account.md#account_cash_entry).`admin_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_cash_entry_rel427` / REL-427 | [account_cash_entry](dictionary/account.md#account_cash_entry).`actor_operator_id` | [account_platform_operator](dictionary/account.md#account_platform_operator).`operator_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_cash_entry_rel428` / REL-428 | [account_cash_entry](dictionary/account.md#account_cash_entry).`approver_operator_id` | [account_platform_operator](dictionary/account.md#account_platform_operator).`operator_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_cash_entry_rel429` / REL-429 | [account_cash_entry](dictionary/account.md#account_cash_entry).`tenant_id, origin_entry_id` | [account_cash_entry](dictionary/account.md#account_cash_entry).`tenant_id, entry_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 批内延迟ALTER |
| `fk_account_cash_entry_rel430` / REL-430 | [account_cash_entry](dictionary/account.md#account_cash_entry).`tenant_id, billing_record_id` | [account_billing_record](dictionary/account.md#account_billing_record).`tenant_id, bill_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_account_configuration_binding_rel394` / REL-394 | [account_configuration_binding](dictionary/account.md#account_configuration_binding).`owner_code, config_key, scope_key, active_version_id` | [account_configuration_version](dictionary/account.md#account_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_customer_invitation_rel376` / REL-376 | [account_customer_invitation](dictionary/account.md#account_customer_invitation).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_customer_invitation_rel377` / REL-377 | [account_customer_invitation](dictionary/account.md#account_customer_invitation).`invitee_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_customer_invitation_rel378` / REL-378 | [account_customer_invitation](dictionary/account.md#account_customer_invitation).`created_by_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_customer_invitation_rel379` / REL-379 | [account_customer_invitation](dictionary/account.md#account_customer_invitation).`accepted_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_customer_invitation_rel380` / REL-380 | [account_customer_invitation](dictionary/account.md#account_customer_invitation).`created_by_operator_id` | [account_platform_operator](dictionary/account.md#account_platform_operator).`operator_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_customer_invitation_rel381` / REL-381 | [account_customer_invitation](dictionary/account.md#account_customer_invitation).`tenant_id, accepted_membership_id` | [account_membership](dictionary/account.md#account_membership).`tenant_id, membership_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_membership_rel105` / REL-105 | [account_membership](dictionary/account.md#account_membership).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_membership_rel176` / REL-176 | [account_membership](dictionary/account.md#account_membership).`account_id` | [account_account](dictionary/account.md#account_account).`account_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_membership_scope_rel106` / REL-106 | [account_membership_scope](dictionary/account.md#account_membership_scope).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_membership_scope_rel177` / REL-177 | [account_membership_scope](dictionary/account.md#account_membership_scope).`tenant_id, membership_id` | [account_membership](dictionary/account.md#account_membership).`tenant_id, membership_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_notification_rel011` / REL-011 | [account_notification](dictionary/account.md#account_notification).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_notification_rel012` / REL-012 | [account_notification](dictionary/account.md#account_notification).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_notification_rel179` / REL-179 | [account_notification](dictionary/account.md#account_notification).`account_id` | [account_account](dictionary/account.md#account_account).`account_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_platform_operator_rel372` / REL-372 | [account_platform_operator](dictionary/account.md#account_platform_operator).`linked_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_points_account_rel006` / REL-006 | [account_points_account](dictionary/account.md#account_points_account).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_points_account_rel007` / REL-007 | [account_points_account](dictionary/account.md#account_points_account).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_points_reservation_rel109` / REL-109 | [account_points_reservation](dictionary/account.md#account_points_reservation).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_account_points_reservation_rel181` / REL-181 | [account_points_reservation](dictionary/account.md#account_points_reservation).`tenant_id, points_account_id` | [account_points_account](dictionary/account.md#account_points_account).`tenant_id, points_account_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_account_recharge_order_rel416` / REL-416 | [account_recharge_order](dictionary/account.md#account_recharge_order).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_recharge_order_rel417` / REL-417 | [account_recharge_order](dictionary/account.md#account_recharge_order).`tenant_id, points_account_id` | [account_points_account](dictionary/account.md#account_points_account).`tenant_id, points_account_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_recharge_order_rel418` / REL-418 | [account_recharge_order](dictionary/account.md#account_recharge_order).`buyer_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_recharge_order_rel419` / REL-419 | [account_recharge_order](dictionary/account.md#account_recharge_order).`pricing_policy_id` | [account_business_policy](dictionary/account.md#account_business_policy).`policy_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_recharge_order_rel420` / REL-420 | [account_recharge_order](dictionary/account.md#account_recharge_order).`tenant_id, receipt_entry_id` | [account_cash_entry](dictionary/account.md#account_cash_entry).`tenant_id, entry_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 批内延迟ALTER |
| `fk_account_recharge_order_rel421` / REL-421 | [account_recharge_order](dictionary/account.md#account_recharge_order).`tenant_id, refund_source_entry_id` | [account_cash_entry](dictionary/account.md#account_cash_entry).`tenant_id, entry_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 批内延迟ALTER |
| `fk_account_recharge_order_rel422` / REL-422 | [account_recharge_order](dictionary/account.md#account_recharge_order).`tenant_id, refund_entry_id` | [account_cash_entry](dictionary/account.md#account_cash_entry).`tenant_id, entry_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 批内延迟ALTER |
| `fk_account_recharge_order_rel423` / REL-423 | [account_recharge_order](dictionary/account.md#account_recharge_order).`tenant_id, refund_reservation_id` | [account_points_reservation](dictionary/account.md#account_points_reservation).`tenant_id, reservation_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_account_recharge_order_rel424` / REL-424 | [account_recharge_order](dictionary/account.md#account_recharge_order).`refund_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_role_capability_rel005` / REL-005 | [account_role_capability](dictionary/account.md#account_role_capability).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_security_audit_rel165` / REL-165 | [account_security_audit](dictionary/account.md#account_security_audit).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_token_revocation_rel178` / REL-178 | [account_token_revocation](dictionary/account.md#account_token_revocation).`account_id` | [account_account](dictionary/account.md#account_account).`account_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_account_workspace_rel104` / REL-104 | [account_workspace](dictionary/account.md#account_workspace).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_ai_budget_reservation_rel253` / REL-253 | [ai_budget_reservation](dictionary/ai.md#ai_budget_reservation).`tenant_id, budget_account_id, currency` | [ai_budget_account](dictionary/ai.md#ai_budget_account).`tenant_id, budget_account_id, currency` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_budget_reservation_rel254` / REL-254 | [ai_budget_reservation](dictionary/ai.md#ai_budget_reservation).`tenant_id, call_id, currency` | [ai_provider_call](dictionary/ai.md#ai_provider_call).`tenant_id, call_id, currency` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_configuration_binding_rel394` / REL-394 | [ai_configuration_binding](dictionary/ai.md#ai_configuration_binding).`owner_code, config_key, scope_key, active_version_id` | [ai_configuration_version](dictionary/ai.md#ai_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_ai_model_version_rel247` / REL-247 | [ai_model_version](dictionary/ai.md#ai_model_version).`provider_account_ref` | [ai_provider_account](dictionary/ai.md#ai_provider_account).`provider_account_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_provider_call_rel248` / REL-248 | [ai_provider_call](dictionary/ai.md#ai_provider_call).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_provider_call_rel249` / REL-249 | [ai_provider_call](dictionary/ai.md#ai_provider_call).`prompt_version_id` | [ai_prompt_version](dictionary/ai.md#ai_prompt_version).`prompt_version_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_provider_call_rel250` / REL-250 | [ai_provider_call](dictionary/ai.md#ai_provider_call).`provider_account_ref, provider_code` | [ai_provider_account](dictionary/ai.md#ai_provider_account).`provider_account_id, provider_code` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_provider_callback_rel251` / REL-251 | [ai_provider_callback](dictionary/ai.md#ai_provider_callback).`tenant_id, call_id` | [ai_provider_call](dictionary/ai.md#ai_provider_call).`tenant_id, call_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_provider_callback_rel252` / REL-252 | [ai_provider_callback](dictionary/ai.md#ai_provider_callback).`provider_account_ref, provider_code` | [ai_provider_account](dictionary/ai.md#ai_provider_account).`provider_account_id, provider_code` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_provider_cost_entry_rel256` / REL-256 | [ai_provider_cost_entry](dictionary/ai.md#ai_provider_cost_entry).`tenant_id, call_id, currency` | [ai_provider_call](dictionary/ai.md#ai_provider_call).`tenant_id, call_id, currency` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_provider_cost_entry_rel257` / REL-257 | [ai_provider_cost_entry](dictionary/ai.md#ai_provider_cost_entry).`tenant_id, budget_account_id, currency` | [ai_budget_account](dictionary/ai.md#ai_budget_account).`tenant_id, budget_account_id, currency` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_provider_cost_entry_rel258` / REL-258 | [ai_provider_cost_entry](dictionary/ai.md#ai_provider_cost_entry).`tenant_id, budget_reservation_id` | [ai_budget_reservation](dictionary/ai.md#ai_budget_reservation).`tenant_id, budget_reservation_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_provider_cost_entry_rel259` / REL-259 | [ai_provider_cost_entry](dictionary/ai.md#ai_provider_cost_entry).`provider_account_ref` | [ai_provider_account](dictionary/ai.md#ai_provider_account).`provider_account_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_ai_provider_cost_entry_rel260` / REL-260 | [ai_provider_cost_entry](dictionary/ai.md#ai_provider_cost_entry).`tenant_id, provider_callback_ref` | [ai_provider_callback](dictionary/ai.md#ai_provider_callback).`tenant_id, callback_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_asset_ai_label_record_rel073` / REL-073 | [asset_ai_label_record](dictionary/asset.md#asset_ai_label_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_ai_label_record_rel204` / REL-204 | [asset_ai_label_record](dictionary/asset.md#asset_ai_label_record).`tenant_id, evidence_object_id` | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_ai_label_record_rel342` / REL-342 | [asset_ai_label_record](dictionary/asset.md#asset_ai_label_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_artifact_rel040` / REL-040 | [asset_artifact](dictionary/asset.md#asset_artifact).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_artifact_rel201` / REL-201 | [asset_artifact](dictionary/asset.md#asset_artifact).`tenant_id, object_id` | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_artifact_rel202` / REL-202 | [asset_artifact](dictionary/asset.md#asset_artifact).`tenant_id, cover_object_id` | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_artifact_rel331` / REL-331 | [asset_artifact](dictionary/asset.md#asset_artifact).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_asset_rel019` / REL-019 | [asset_asset](dictionary/asset.md#asset_asset).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_asset_rel188` / REL-188 | [asset_asset](dictionary/asset.md#asset_asset).`tenant_id, library_id, category_id` | [asset_category](dictionary/asset.md#asset_category).`tenant_id, library_id, category_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_asset_rel191` / REL-191 | [asset_asset](dictionary/asset.md#asset_asset).`tenant_id, asset_id, current_version_id` | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id, asset_id, version_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 批内延迟ALTER |
| `fk_asset_asset_rel324` / REL-324 | [asset_asset](dictionary/asset.md#asset_asset).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_asset_license_rel205` / REL-205 | [asset_asset_license](dictionary/asset.md#asset_asset_license).`tenant_id, evidence_object_id` | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_asset_license_rel214` / REL-214 | [asset_asset_license](dictionary/asset.md#asset_asset_license).`tenant_id, workspace_id, asset_version_id` | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id, workspace_id, version_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 批内延迟ALTER |
| `fk_asset_asset_reference_rel137` / REL-137 | [asset_asset_reference](dictionary/asset.md#asset_asset_reference).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_asset_reference_rel215` / REL-215 | [asset_asset_reference](dictionary/asset.md#asset_asset_reference).`tenant_id, source_version_id` | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id, version_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_asset_reference_rel360` / REL-360 | [asset_asset_reference](dictionary/asset.md#asset_asset_reference).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_asset_version_rel022` / REL-022 | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_asset_version_rel190` / REL-190 | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id, library_id, asset_id` | [asset_asset](dictionary/asset.md#asset_asset).`tenant_id, library_id, asset_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 批内延迟ALTER |
| `fk_asset_asset_version_rel192` / REL-192 | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id, object_id` | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_asset_version_rel325` / REL-325 | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_audit_record_rel299` / REL-299 | [asset_audit_record](dictionary/asset.md#asset_audit_record).`tenant_id, workflow_run_ref` | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_asset_avatar_rel037` / REL-037 | [asset_avatar](dictionary/asset.md#asset_avatar).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_avatar_rel200` / REL-200 | [asset_avatar](dictionary/asset.md#asset_avatar).`tenant_id, license_evidence_object_id` | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_avatar_rel330` / REL-330 | [asset_avatar](dictionary/asset.md#asset_avatar).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_brand_profile_rel320` / REL-320 | [asset_brand_profile](dictionary/asset.md#asset_brand_profile).`tenant_id, library_id, brand_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_business_hierarchy_rel304` / REL-304 | [asset_business_hierarchy](dictionary/asset.md#asset_business_hierarchy).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_business_hierarchy_rel310` / REL-310 | [asset_business_hierarchy](dictionary/asset.md#asset_business_hierarchy).`tenant_id, library_id, active_schema_id` | [asset_hierarchy_schema](dictionary/asset.md#asset_hierarchy_schema).`tenant_id, library_id, schema_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_business_node_rel305` / REL-305 | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_business_node_rel311` / REL-311 | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, parent_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_business_node_closure_rel306` / REL-306 | [asset_business_node_closure](dictionary/asset.md#asset_business_node_closure).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_business_node_closure_rel312` / REL-312 | [asset_business_node_closure](dictionary/asset.md#asset_business_node_closure).`tenant_id, library_id, ancestor_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_business_node_closure_rel313` / REL-313 | [asset_business_node_closure](dictionary/asset.md#asset_business_node_closure).`tenant_id, library_id, descendant_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_category_rel016` / REL-016 | [asset_category](dictionary/asset.md#asset_category).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_category_rel187` / REL-187 | [asset_category](dictionary/asset.md#asset_category).`tenant_id, library_id, parent_id` | [asset_category](dictionary/asset.md#asset_category).`tenant_id, library_id, category_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_category_rel323` / REL-323 | [asset_category](dictionary/asset.md#asset_category).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_chunk_rel031` / REL-031 | [asset_chunk](dictionary/asset.md#asset_chunk).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_chunk_rel195` / REL-195 | [asset_chunk](dictionary/asset.md#asset_chunk).`tenant_id, asset_uid, asset_version_id` | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id, asset_id, version_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 批内延迟ALTER |
| `fk_asset_chunk_rel196` / REL-196 | [asset_chunk](dictionary/asset.md#asset_chunk).`tenant_id, library_id, knowledge_id` | [asset_knowledge](dictionary/asset.md#asset_knowledge).`tenant_id, library_id, knowledge_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_chunk_rel197` / REL-197 | [asset_chunk](dictionary/asset.md#asset_chunk).`tenant_id, index_version_id` | [asset_index_version](dictionary/asset.md#asset_index_version).`tenant_id, index_version_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_chunk_rel328` / REL-328 | [asset_chunk](dictionary/asset.md#asset_chunk).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_company_profile_rel308` / REL-308 | [asset_company_profile](dictionary/asset.md#asset_company_profile).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_company_profile_rel318` / REL-318 | [asset_company_profile](dictionary/asset.md#asset_company_profile).`tenant_id, library_id, node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_configuration_binding_rel394` / REL-394 | [asset_configuration_binding](dictionary/asset.md#asset_configuration_binding).`owner_code, config_key, scope_key, active_version_id` | [asset_configuration_version](dictionary/asset.md#asset_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_asset_custom_field_def_rel043` / REL-043 | [asset_custom_field_def](dictionary/asset.md#asset_custom_field_def).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_custom_field_def_rel332` / REL-332 | [asset_custom_field_def](dictionary/asset.md#asset_custom_field_def).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_custom_field_value_rel046` / REL-046 | [asset_custom_field_value](dictionary/asset.md#asset_custom_field_value).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_custom_field_value_rel209` / REL-209 | [asset_custom_field_value](dictionary/asset.md#asset_custom_field_value).`tenant_id, library_id, field_id` | [asset_custom_field_def](dictionary/asset.md#asset_custom_field_def).`tenant_id, library_id, field_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_custom_field_value_rel333` / REL-333 | [asset_custom_field_value](dictionary/asset.md#asset_custom_field_value).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_export_file_rel052` / REL-052 | [asset_export_file](dictionary/asset.md#asset_export_file).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_export_file_rel203` / REL-203 | [asset_export_file](dictionary/asset.md#asset_export_file).`tenant_id, object_id` | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_export_file_rel285` / REL-285 | [asset_export_file](dictionary/asset.md#asset_export_file).`tenant_id, workflow_run_id` | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_asset_export_file_rel335` / REL-335 | [asset_export_file](dictionary/asset.md#asset_export_file).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_export_record_rel055` / REL-055 | [asset_export_record](dictionary/asset.md#asset_export_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_export_record_rel212` / REL-212 | [asset_export_record](dictionary/asset.md#asset_export_record).`tenant_id, artifact_id` | [asset_artifact](dictionary/asset.md#asset_artifact).`tenant_id, artifact_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_asset_export_record_rel213` / REL-213 | [asset_export_record](dictionary/asset.md#asset_export_record).`tenant_id, export_file_id` | [asset_export_file](dictionary/asset.md#asset_export_file).`tenant_id, export_file_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_asset_export_record_rel336` / REL-336 | [asset_export_record](dictionary/asset.md#asset_export_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_hierarchy_change_rel307` / REL-307 | [asset_hierarchy_change](dictionary/asset.md#asset_hierarchy_change).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_hierarchy_change_rel314` / REL-314 | [asset_hierarchy_change](dictionary/asset.md#asset_hierarchy_change).`tenant_id, library_id, before_schema_id` | [asset_hierarchy_schema](dictionary/asset.md#asset_hierarchy_schema).`tenant_id, library_id, schema_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_hierarchy_change_rel315` / REL-315 | [asset_hierarchy_change](dictionary/asset.md#asset_hierarchy_change).`tenant_id, library_id, after_schema_id` | [asset_hierarchy_schema](dictionary/asset.md#asset_hierarchy_schema).`tenant_id, library_id, schema_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_hierarchy_change_rel316` / REL-316 | [asset_hierarchy_change](dictionary/asset.md#asset_hierarchy_change).`tenant_id, library_id, target_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_hierarchy_change_rel317` / REL-317 | [asset_hierarchy_change](dictionary/asset.md#asset_hierarchy_change).`tenant_id, library_id, inverse_of_change_id` | [asset_hierarchy_change](dictionary/asset.md#asset_hierarchy_change).`tenant_id, library_id, change_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_hierarchy_schema_rel303` / REL-303 | [asset_hierarchy_schema](dictionary/asset.md#asset_hierarchy_schema).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_index_sync_task_rel146` / REL-146 | [asset_index_sync_task](dictionary/asset.md#asset_index_sync_task).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_index_sync_task_rel216` / REL-216 | [asset_index_sync_task](dictionary/asset.md#asset_index_sync_task).`tenant_id, index_version_id` | [asset_index_version](dictionary/asset.md#asset_index_version).`tenant_id, index_version_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_index_sync_task_rel363` / REL-363 | [asset_index_sync_task](dictionary/asset.md#asset_index_sync_task).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_index_version_rel143` / REL-143 | [asset_index_version](dictionary/asset.md#asset_index_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_index_version_rel362` / REL-362 | [asset_index_version](dictionary/asset.md#asset_index_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_knowledge_rel034` / REL-034 | [asset_knowledge](dictionary/asset.md#asset_knowledge).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_knowledge_rel198` / REL-198 | [asset_knowledge](dictionary/asset.md#asset_knowledge).`tenant_id, object_id` | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_knowledge_rel199` / REL-199 | [asset_knowledge](dictionary/asset.md#asset_knowledge).`tenant_id, license_evidence_object_id` | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, object_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_knowledge_rel284` / REL-284 | [asset_knowledge](dictionary/asset.md#asset_knowledge).`tenant_id, workflow_run_id` | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_knowledge_rel329` / REL-329 | [asset_knowledge](dictionary/asset.md#asset_knowledge).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_migration_record_rel049` / REL-049 | [asset_migration_record](dictionary/asset.md#asset_migration_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_migration_record_rel210` / REL-210 | [asset_migration_record](dictionary/asset.md#asset_migration_record).`tenant_id, from_library` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_migration_record_rel211` / REL-211 | [asset_migration_record](dictionary/asset.md#asset_migration_record).`tenant_id, to_library` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_migration_record_rel334` / REL-334 | [asset_migration_record](dictionary/asset.md#asset_migration_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_model_access_policy_rel149` / REL-149 | [asset_model_access_policy](dictionary/asset.md#asset_model_access_policy).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_model_access_policy_rel364` / REL-364 | [asset_model_access_policy](dictionary/asset.md#asset_model_access_policy).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_object_manifest_rel140` / REL-140 | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_object_manifest_rel361` / REL-361 | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_parse_task_rel025` / REL-025 | [asset_parse_task](dictionary/asset.md#asset_parse_task).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_parse_task_rel193` / REL-193 | [asset_parse_task](dictionary/asset.md#asset_parse_task).`tenant_id, library_id, asset_id` | [asset_asset](dictionary/asset.md#asset_asset).`tenant_id, library_id, asset_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_parse_task_rel283` / REL-283 | [asset_parse_task](dictionary/asset.md#asset_parse_task).`tenant_id, workflow_run_id` | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_asset_parse_task_rel301` / REL-301 | [asset_parse_task](dictionary/asset.md#asset_parse_task).`tenant_id, asset_id, asset_version_id` | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id, asset_id, version_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_parse_task_rel326` / REL-326 | [asset_parse_task](dictionary/asset.md#asset_parse_task).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_asset_product_profile_rel309` / REL-309 | [asset_product_profile](dictionary/asset.md#asset_product_profile).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_product_profile_rel319` / REL-319 | [asset_product_profile](dictionary/asset.md#asset_product_profile).`tenant_id, library_id, node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_stage_cache_rel028` / REL-028 | [asset_stage_cache](dictionary/asset.md#asset_stage_cache).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_stage_cache_rel194` / REL-194 | [asset_stage_cache](dictionary/asset.md#asset_stage_cache).`tenant_id, asset_uid, asset_version_id` | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id, asset_id, version_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 批内延迟ALTER |
| `fk_asset_stage_cache_rel327` / REL-327 | [asset_stage_cache](dictionary/asset.md#asset_stage_cache).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_asset_workflow_approval_rel298` / REL-298 | [asset_workflow_approval](dictionary/asset.md#asset_workflow_approval).`tenant_id, run_id` | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_asset_workflow_attempt_rel296` / REL-296 | [asset_workflow_attempt](dictionary/asset.md#asset_workflow_attempt).`tenant_id, run_id` | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_asset_workflow_event_rel297` / REL-297 | [asset_workflow_event](dictionary/asset.md#asset_workflow_event).`tenant_id, run_id` | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_asset_workflow_step_rel295` / REL-295 | [asset_workflow_step](dictionary/asset.md#asset_workflow_step).`tenant_id, run_id` | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_conversation_audit_record_rel299` / REL-299 | [conversation_audit_record](dictionary/conversation.md#conversation_audit_record).`tenant_id, workflow_run_ref` | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_conversation_configuration_binding_rel394` / REL-394 | [conversation_configuration_binding](dictionary/conversation.md#conversation_configuration_binding).`owner_code, config_key, scope_key, active_version_id` | [conversation_configuration_version](dictionary/conversation.md#conversation_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_conversation_conversation_message_rel409` / REL-409 | [conversation_conversation_message](dictionary/conversation.md#conversation_conversation_message).`tenant_id, owner_account_id, conversation_id` | [conversation_conversation](dictionary/conversation.md#conversation_conversation).`tenant_id, owner_account_id, conversation_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_conversation_conversation_message_rel410` / REL-410 | [conversation_conversation_message](dictionary/conversation.md#conversation_conversation_message).`tenant_id, owner_account_id, conversation_id, turn_id` | [conversation_conversation_turn](dictionary/conversation.md#conversation_conversation_turn).`tenant_id, owner_account_id, conversation_id, turn_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_conversation_conversation_turn_rel408` / REL-408 | [conversation_conversation_turn](dictionary/conversation.md#conversation_conversation_turn).`tenant_id, owner_account_id, conversation_id` | [conversation_conversation](dictionary/conversation.md#conversation_conversation).`tenant_id, owner_account_id, conversation_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_conversation_conversation_turn_rel413` / REL-413 | [conversation_conversation_turn](dictionary/conversation.md#conversation_conversation_turn).`tenant_id, owner_account_id, conversation_id, run_id` | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`tenant_id, private_account_id, conversation_id, run_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_conversation_workflow_approval_rel298` / REL-298 | [conversation_workflow_approval](dictionary/conversation.md#conversation_workflow_approval).`tenant_id, run_id` | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_conversation_workflow_attempt_rel296` / REL-296 | [conversation_workflow_attempt](dictionary/conversation.md#conversation_workflow_attempt).`tenant_id, run_id` | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_conversation_workflow_event_rel297` / REL-297 | [conversation_workflow_event](dictionary/conversation.md#conversation_workflow_event).`tenant_id, run_id` | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_conversation_workflow_step_rel295` / REL-295 | [conversation_workflow_step](dictionary/conversation.md#conversation_workflow_step).`tenant_id, run_id` | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_distribution_audit_record_rel299` / REL-299 | [distribution_audit_record](dictionary/distribution.md#distribution_audit_record).`tenant_id, workflow_run_ref` | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_distribution_configuration_binding_rel394` / REL-394 | [distribution_configuration_binding](dictionary/distribution.md#distribution_configuration_binding).`owner_code, config_key, scope_key, active_version_id` | [distribution_configuration_version](dictionary/distribution.md#distribution_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_distribution_credential_version_rel431` / REL-431 | [distribution_credential_version](dictionary/distribution.md#distribution_credential_version).`tenant_id, pa_id` | [distribution_platform_account](dictionary/distribution.md#distribution_platform_account).`tenant_id, pa_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_distribution_publish_receipt_rel232` / REL-232 | [distribution_publish_receipt](dictionary/distribution.md#distribution_publish_receipt).`tenant_id, publish_id` | [distribution_publish_task](dictionary/distribution.md#distribution_publish_task).`tenant_id, publish_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_distribution_publish_receipt_rel233` / REL-233 | [distribution_publish_receipt](dictionary/distribution.md#distribution_publish_receipt).`tenant_id, provider_account_ref` | [distribution_platform_account](dictionary/distribution.md#distribution_platform_account).`tenant_id, pa_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_distribution_publish_task_rel229` / REL-229 | [distribution_publish_task](dictionary/distribution.md#distribution_publish_task).`tenant_id, library_id, platform_account_id` | [distribution_platform_account](dictionary/distribution.md#distribution_platform_account).`tenant_id, library_id, pa_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_distribution_publish_task_rel290` / REL-290 | [distribution_publish_task](dictionary/distribution.md#distribution_publish_task).`tenant_id, workflow_run_id` | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_distribution_workflow_approval_rel298` / REL-298 | [distribution_workflow_approval](dictionary/distribution.md#distribution_workflow_approval).`tenant_id, run_id` | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_distribution_workflow_attempt_rel296` / REL-296 | [distribution_workflow_attempt](dictionary/distribution.md#distribution_workflow_attempt).`tenant_id, run_id` | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_distribution_workflow_event_rel297` / REL-297 | [distribution_workflow_event](dictionary/distribution.md#distribution_workflow_event).`tenant_id, run_id` | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_distribution_workflow_step_rel295` / REL-295 | [distribution_workflow_step](dictionary/distribution.md#distribution_workflow_step).`tenant_id, run_id` | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_insight_audit_record_rel299` / REL-299 | [insight_audit_record](dictionary/insight.md#insight_audit_record).`tenant_id, workflow_run_ref` | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_insight_configuration_binding_rel394` / REL-394 | [insight_configuration_binding](dictionary/insight.md#insight_configuration_binding).`owner_code, config_key, scope_key, active_version_id` | [insight_configuration_version](dictionary/insight.md#insight_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_insight_data_import_rel291` / REL-291 | [insight_data_import](dictionary/insight.md#insight_data_import).`tenant_id, workflow_run_id` | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_insight_import_row_error_rel237` / REL-237 | [insight_import_row_error](dictionary/insight.md#insight_import_row_error).`tenant_id, import_id` | [insight_data_import](dictionary/insight.md#insight_data_import).`tenant_id, import_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_insight_iteration_suggestion_rel238` / REL-238 | [insight_iteration_suggestion](dictionary/insight.md#insight_iteration_suggestion).`tenant_id, report_id` | [insight_report](dictionary/insight.md#insight_report).`tenant_id, report_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_insight_market_call_rel444` / REL-444 | [insight_market_call](dictionary/insight.md#insight_market_call).`tenant_id, query_id` | [insight_market_query](dictionary/insight.md#insight_market_query).`tenant_id, query_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_insight_market_evidence_rel449` / REL-449 | [insight_market_evidence](dictionary/insight.md#insight_market_evidence).`tenant_id, query_id` | [insight_market_query](dictionary/insight.md#insight_market_query).`tenant_id, query_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_insight_market_evidence_rel450` / REL-450 | [insight_market_evidence](dictionary/insight.md#insight_market_evidence).`tenant_id, call_id` | [insight_market_call](dictionary/insight.md#insight_market_call).`tenant_id, call_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 建表内 |
| `fk_insight_market_query_rel439` / REL-439 | [insight_market_query](dictionary/insight.md#insight_market_query).`tenant_id, budget_ref` | [insight_market_budget](dictionary/insight.md#insight_market_budget).`tenant_id, budget_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 批内延迟ALTER |
| `fk_insight_report_rel293` / REL-293 | [insight_report](dictionary/insight.md#insight_report).`tenant_id, workflow_run_id` | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_insight_sync_task_rel292` / REL-292 | [insight_sync_task](dictionary/insight.md#insight_sync_task).`tenant_id, workflow_run_id` | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_insight_workflow_approval_rel298` / REL-298 | [insight_workflow_approval](dictionary/insight.md#insight_workflow_approval).`tenant_id, run_id` | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_insight_workflow_attempt_rel296` / REL-296 | [insight_workflow_attempt](dictionary/insight.md#insight_workflow_attempt).`tenant_id, run_id` | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_insight_workflow_event_rel297` / REL-297 | [insight_workflow_event](dictionary/insight.md#insight_workflow_event).`tenant_id, run_id` | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_insight_workflow_step_rel295` / REL-295 | [insight_workflow_step](dictionary/insight.md#insight_workflow_step).`tenant_id, run_id` | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_plan_audit_record_rel299` / REL-299 | [plan_audit_record](dictionary/plan.md#plan_audit_record).`tenant_id, workflow_run_ref` | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_plan_configuration_binding_rel394` / REL-394 | [plan_configuration_binding](dictionary/plan.md#plan_configuration_binding).`owner_code, config_key, scope_key, active_version_id` | [plan_configuration_version](dictionary/plan.md#plan_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_plan_content_item_rel217` / REL-217 | [plan_content_item](dictionary/plan.md#plan_content_item).`tenant_id, library_id, plan_id` | [plan_plan](dictionary/plan.md#plan_plan).`tenant_id, library_id, plan_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 建表内 |
| `fk_plan_content_item_rel219` / REL-219 | [plan_content_item](dictionary/plan.md#plan_content_item).`tenant_id, content_id, current_script_revision_id` | [plan_script_revision](dictionary/plan.md#plan_script_revision).`tenant_id, content_id, script_revision_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 批内延迟ALTER |
| `fk_plan_content_item_rel220` / REL-220 | [plan_content_item](dictionary/plan.md#plan_content_item).`tenant_id, content_id, confirmed_script_revision_id` | [plan_script_revision](dictionary/plan.md#plan_script_revision).`tenant_id, content_id, script_revision_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 批内延迟ALTER |
| `fk_plan_plan_rel286` / REL-286 | [plan_plan](dictionary/plan.md#plan_plan).`tenant_id, workflow_run_id` | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_plan_script_revision_rel218` / REL-218 | [plan_script_revision](dictionary/plan.md#plan_script_revision).`tenant_id, library_id, content_id` | [plan_content_item](dictionary/plan.md#plan_content_item).`tenant_id, library_id, content_id` | [ddl-DB-02.sql](ddl-DB-02.sql) / 批内延迟ALTER |
| `fk_plan_workflow_approval_rel298` / REL-298 | [plan_workflow_approval](dictionary/plan.md#plan_workflow_approval).`tenant_id, run_id` | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_plan_workflow_attempt_rel296` / REL-296 | [plan_workflow_attempt](dictionary/plan.md#plan_workflow_attempt).`tenant_id, run_id` | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_plan_workflow_event_rel297` / REL-297 | [plan_workflow_event](dictionary/plan.md#plan_workflow_event).`tenant_id, run_id` | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_plan_workflow_step_rel295` / REL-295 | [plan_workflow_step](dictionary/plan.md#plan_workflow_step).`tenant_id, run_id` | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_audit_record_rel299` / REL-299 | [production_audit_record](dictionary/production.md#production_audit_record).`tenant_id, workflow_run_ref` | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_configuration_binding_rel394` / REL-394 | [production_configuration_binding](dictionary/production.md#production_configuration_binding).`owner_code, config_key, scope_key, active_version_id` | [production_configuration_version](dictionary/production.md#production_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_production_edit_version_rel221` / REL-221 | [production_edit_version](dictionary/production.md#production_edit_version).`tenant_id, library_id, task_id` | [production_generate_task](dictionary/production.md#production_generate_task).`tenant_id, library_id, task_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_edit_version_rel222` / REL-222 | [production_edit_version](dictionary/production.md#production_edit_version).`tenant_id, task_id, parent_edit_id` | [production_edit_version](dictionary/production.md#production_edit_version).`tenant_id, task_id, edit_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_edit_version_rel288` / REL-288 | [production_edit_version](dictionary/production.md#production_edit_version).`tenant_id, render_run_id` | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_generate_task_rel287` / REL-287 | [production_generate_task](dictionary/production.md#production_generate_task).`tenant_id, workflow_run_id` | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_generate_task_rel300` / REL-300 | [production_generate_task](dictionary/production.md#production_generate_task).`tenant_id, approval_ref` | [production_workflow_approval](dictionary/production.md#production_workflow_approval).`tenant_id, approval_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_regen_shot_rel223` / REL-223 | [production_regen_shot](dictionary/production.md#production_regen_shot).`tenant_id, edit_id` | [production_edit_version](dictionary/production.md#production_edit_version).`tenant_id, edit_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_regen_shot_rel289` / REL-289 | [production_regen_shot](dictionary/production.md#production_regen_shot).`tenant_id, workflow_run_id` | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_workflow_approval_rel298` / REL-298 | [production_workflow_approval](dictionary/production.md#production_workflow_approval).`tenant_id, run_id` | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_workflow_attempt_rel296` / REL-296 | [production_workflow_attempt](dictionary/production.md#production_workflow_attempt).`tenant_id, run_id` | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_workflow_event_rel297` / REL-297 | [production_workflow_event](dictionary/production.md#production_workflow_event).`tenant_id, run_id` | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_production_workflow_step_rel295` / REL-295 | [production_workflow_step](dictionary/production.md#production_workflow_step).`tenant_id, run_id` | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_viral_audit_record_rel299` / REL-299 | [viral_audit_record](dictionary/viral.md#viral_audit_record).`tenant_id, workflow_run_ref` | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_viral_configuration_binding_rel394` / REL-394 | [viral_configuration_binding](dictionary/viral.md#viral_configuration_binding).`owner_code, config_key, scope_key, active_version_id` | [viral_configuration_version](dictionary/viral.md#viral_configuration_version).`owner_code, config_key, scope_key, config_version_id` | [ddl-DB-01.sql](ddl-DB-01.sql) / 建表内 |
| `fk_viral_viral_rel242` / REL-242 | [viral_viral](dictionary/viral.md#viral_viral).`tenant_id, viral_id, current_version_id` | [viral_viral_version](dictionary/viral.md#viral_viral_version).`tenant_id, viral_id, version_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 批内延迟ALTER |
| `fk_viral_viral_rel294` / REL-294 | [viral_viral](dictionary/viral.md#viral_viral).`tenant_id, workflow_run_id` | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`tenant_id, run_id` | [ddl-99-finalize.sql](ddl-99-finalize.sql) / finalize补齐 |
| `fk_viral_viral_version_rel241` / REL-241 | [viral_viral_version](dictionary/viral.md#viral_viral_version).`tenant_id, library_id, viral_id` | [viral_viral](dictionary/viral.md#viral_viral).`tenant_id, library_id, viral_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 批内延迟ALTER |
| `fk_viral_viral_video_rel243` / REL-243 | [viral_viral_video](dictionary/viral.md#viral_viral_video).`tenant_id, viral_id, version_id` | [viral_viral_version](dictionary/viral.md#viral_viral_version).`tenant_id, viral_id, version_id` | [ddl-DB-04.sql](ddl-DB-04.sql) / 批内延迟ALTER |
| `fk_viral_workflow_approval_rel298` / REL-298 | [viral_workflow_approval](dictionary/viral.md#viral_workflow_approval).`tenant_id, run_id` | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_viral_workflow_attempt_rel296` / REL-296 | [viral_workflow_attempt](dictionary/viral.md#viral_workflow_attempt).`tenant_id, run_id` | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_viral_workflow_event_rel297` / REL-297 | [viral_workflow_event](dictionary/viral.md#viral_workflow_event).`tenant_id, run_id` | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |
| `fk_viral_workflow_step_rel295` / REL-295 | [viral_workflow_step](dictionary/viral.md#viral_workflow_step).`tenant_id, run_id` | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`tenant_id, run_id` | [ddl-DB-03.sql](ddl-DB-03.sql) / 建表内 |

## 4. 激活表的全部618条逻辑引用

以下关系由应用维护；不在MySQL创建FK，也不授权跨模块SQL。复合列需整体校验，授权成功不等于目标命令已提交；未知结果查原幂等回执，不能盲重发付费/发布。多态资源类型、JSON数组、hash/ref按受控schema补充验证。

| 关系ID（模板展开后可重复） | 子表与列 | 目标表与列 | 设计基数 |
| --- | --- | --- | --- |
| REL-375 | [account_admin_operation](dictionary/account.md#account_admin_operation).`target_tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-172 | [account_alert_record](dictionary/account.md#account_alert_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-173 | [account_alert_record](dictionary/account.md#account_alert_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-174 | [account_alert_record](dictionary/account.md#account_alert_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-371 | [account_alert_record](dictionary/account.md#account_alert_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-010 | [account_billing_record](dictionary/account.md#account_billing_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-321 | [account_billing_record](dictionary/account.md#account_billing_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-389 | [account_configuration_binding](dictionary/account.md#account_configuration_binding).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-390 | [account_configuration_binding](dictionary/account.md#account_configuration_binding).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-391 | [account_configuration_binding](dictionary/account.md#account_configuration_binding).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-392 | [account_configuration_binding](dictionary/account.md#account_configuration_binding).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-393 | [account_configuration_binding](dictionary/account.md#account_configuration_binding).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-384 | [account_configuration_version](dictionary/account.md#account_configuration_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-385 | [account_configuration_version](dictionary/account.md#account_configuration_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-386 | [account_configuration_version](dictionary/account.md#account_configuration_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-387 | [account_configuration_version](dictionary/account.md#account_configuration_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-388 | [account_configuration_version](dictionary/account.md#account_configuration_version).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-169 | [account_dead_letter](dictionary/account.md#account_dead_letter).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-170 | [account_dead_letter](dictionary/account.md#account_dead_letter).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-171 | [account_dead_letter](dictionary/account.md#account_dead_letter).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-370 | [account_dead_letter](dictionary/account.md#account_dead_letter).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-132 | [account_idempotency_record](dictionary/account.md#account_idempotency_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-131 | [account_inbox_receipt](dictionary/account.md#account_inbox_receipt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-013 | [account_notification](dictionary/account.md#account_notification).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-322 | [account_notification](dictionary/account.md#account_notification).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-128 | [account_outbox_event](dictionary/account.md#account_outbox_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-129 | [account_outbox_event](dictionary/account.md#account_outbox_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-130 | [account_outbox_event](dictionary/account.md#account_outbox_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-359 | [account_outbox_event](dictionary/account.md#account_outbox_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-172 | [ai_alert_record](dictionary/ai.md#ai_alert_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-173 | [ai_alert_record](dictionary/ai.md#ai_alert_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-174 | [ai_alert_record](dictionary/ai.md#ai_alert_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-371 | [ai_alert_record](dictionary/ai.md#ai_alert_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-154 | [ai_budget_account](dictionary/ai.md#ai_budget_account).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-155 | [ai_budget_reservation](dictionary/ai.md#ai_budget_reservation).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-389 | [ai_configuration_binding](dictionary/ai.md#ai_configuration_binding).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-390 | [ai_configuration_binding](dictionary/ai.md#ai_configuration_binding).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-391 | [ai_configuration_binding](dictionary/ai.md#ai_configuration_binding).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-392 | [ai_configuration_binding](dictionary/ai.md#ai_configuration_binding).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-393 | [ai_configuration_binding](dictionary/ai.md#ai_configuration_binding).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-384 | [ai_configuration_version](dictionary/ai.md#ai_configuration_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-385 | [ai_configuration_version](dictionary/ai.md#ai_configuration_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-386 | [ai_configuration_version](dictionary/ai.md#ai_configuration_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-387 | [ai_configuration_version](dictionary/ai.md#ai_configuration_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-388 | [ai_configuration_version](dictionary/ai.md#ai_configuration_version).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-169 | [ai_dead_letter](dictionary/ai.md#ai_dead_letter).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-170 | [ai_dead_letter](dictionary/ai.md#ai_dead_letter).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-171 | [ai_dead_letter](dictionary/ai.md#ai_dead_letter).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-370 | [ai_dead_letter](dictionary/ai.md#ai_dead_letter).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-132 | [ai_idempotency_record](dictionary/ai.md#ai_idempotency_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-131 | [ai_inbox_receipt](dictionary/ai.md#ai_inbox_receipt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-128 | [ai_outbox_event](dictionary/ai.md#ai_outbox_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-129 | [ai_outbox_event](dictionary/ai.md#ai_outbox_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-130 | [ai_outbox_event](dictionary/ai.md#ai_outbox_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-359 | [ai_outbox_event](dictionary/ai.md#ai_outbox_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-150 | [ai_provider_call](dictionary/ai.md#ai_provider_call).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-151 | [ai_provider_call](dictionary/ai.md#ai_provider_call).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-152 | [ai_provider_call](dictionary/ai.md#ai_provider_call).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-255 | [ai_provider_call](dictionary/ai.md#ai_provider_call).`budget_reservation_id` | [ai_budget_reservation](dictionary/ai.md#ai_budget_reservation).`budget_reservation_id` | 1:1 |
| REL-365 | [ai_provider_call](dictionary/ai.md#ai_provider_call).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-412 | [ai_provider_call](dictionary/ai.md#ai_provider_call).`private_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-153 | [ai_provider_callback](dictionary/ai.md#ai_provider_callback).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-175 | [ai_provider_cost_entry](dictionary/ai.md#ai_provider_cost_entry).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-071 | [asset_ai_label_record](dictionary/asset.md#asset_ai_label_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-072 | [asset_ai_label_record](dictionary/asset.md#asset_ai_label_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-172 | [asset_alert_record](dictionary/asset.md#asset_alert_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-173 | [asset_alert_record](dictionary/asset.md#asset_alert_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-174 | [asset_alert_record](dictionary/asset.md#asset_alert_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-371 | [asset_alert_record](dictionary/asset.md#asset_alert_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-038 | [asset_artifact](dictionary/asset.md#asset_artifact).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-039 | [asset_artifact](dictionary/asset.md#asset_artifact).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-206 | [asset_artifact](dictionary/asset.md#asset_artifact).`content_id` | [plan_content_item](dictionary/plan.md#plan_content_item).`content_id` | N:1 |
| REL-207 | [asset_artifact](dictionary/asset.md#asset_artifact).`task_id` | [production_generate_task](dictionary/production.md#production_generate_task).`task_id` | N:1 |
| REL-208 | [asset_artifact](dictionary/asset.md#asset_artifact).`edit_version_ref` | [production_edit_version](dictionary/production.md#production_edit_version).`edit_id` | N:1 |
| REL-264 | [asset_artifact](dictionary/asset.md#asset_artifact).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-017 | [asset_asset](dictionary/asset.md#asset_asset).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-018 | [asset_asset](dictionary/asset.md#asset_asset).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-133 | [asset_asset_license](dictionary/asset.md#asset_asset_license).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-134 | [asset_asset_license](dictionary/asset.md#asset_asset_license).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-135 | [asset_asset_reference](dictionary/asset.md#asset_asset_reference).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-136 | [asset_asset_reference](dictionary/asset.md#asset_asset_reference).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-020 | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-021 | [asset_asset_version](dictionary/asset.md#asset_asset_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-166 | [asset_audit_record](dictionary/asset.md#asset_audit_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-167 | [asset_audit_record](dictionary/asset.md#asset_audit_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-168 | [asset_audit_record](dictionary/asset.md#asset_audit_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-282 | [asset_audit_record](dictionary/asset.md#asset_audit_record).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-369 | [asset_audit_record](dictionary/asset.md#asset_audit_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-035 | [asset_avatar](dictionary/asset.md#asset_avatar).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-036 | [asset_avatar](dictionary/asset.md#asset_avatar).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-001 | [asset_brand_profile](dictionary/asset.md#asset_brand_profile).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-002 | [asset_brand_profile](dictionary/asset.md#asset_brand_profile).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-014 | [asset_category](dictionary/asset.md#asset_category).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-015 | [asset_category](dictionary/asset.md#asset_category).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-029 | [asset_chunk](dictionary/asset.md#asset_chunk).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-030 | [asset_chunk](dictionary/asset.md#asset_chunk).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-263 | [asset_chunk](dictionary/asset.md#asset_chunk).`embedding_model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-389 | [asset_configuration_binding](dictionary/asset.md#asset_configuration_binding).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-390 | [asset_configuration_binding](dictionary/asset.md#asset_configuration_binding).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-391 | [asset_configuration_binding](dictionary/asset.md#asset_configuration_binding).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-392 | [asset_configuration_binding](dictionary/asset.md#asset_configuration_binding).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-393 | [asset_configuration_binding](dictionary/asset.md#asset_configuration_binding).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-384 | [asset_configuration_version](dictionary/asset.md#asset_configuration_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-385 | [asset_configuration_version](dictionary/asset.md#asset_configuration_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-386 | [asset_configuration_version](dictionary/asset.md#asset_configuration_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-387 | [asset_configuration_version](dictionary/asset.md#asset_configuration_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-388 | [asset_configuration_version](dictionary/asset.md#asset_configuration_version).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-041 | [asset_custom_field_def](dictionary/asset.md#asset_custom_field_def).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-042 | [asset_custom_field_def](dictionary/asset.md#asset_custom_field_def).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-044 | [asset_custom_field_value](dictionary/asset.md#asset_custom_field_value).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-045 | [asset_custom_field_value](dictionary/asset.md#asset_custom_field_value).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-169 | [asset_dead_letter](dictionary/asset.md#asset_dead_letter).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-170 | [asset_dead_letter](dictionary/asset.md#asset_dead_letter).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-171 | [asset_dead_letter](dictionary/asset.md#asset_dead_letter).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-370 | [asset_dead_letter](dictionary/asset.md#asset_dead_letter).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-050 | [asset_export_file](dictionary/asset.md#asset_export_file).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-051 | [asset_export_file](dictionary/asset.md#asset_export_file).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-053 | [asset_export_record](dictionary/asset.md#asset_export_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-054 | [asset_export_record](dictionary/asset.md#asset_export_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-132 | [asset_idempotency_record](dictionary/asset.md#asset_idempotency_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-131 | [asset_inbox_receipt](dictionary/asset.md#asset_inbox_receipt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-144 | [asset_index_sync_task](dictionary/asset.md#asset_index_sync_task).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-145 | [asset_index_sync_task](dictionary/asset.md#asset_index_sync_task).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-141 | [asset_index_version](dictionary/asset.md#asset_index_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-142 | [asset_index_version](dictionary/asset.md#asset_index_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-280 | [asset_index_version](dictionary/asset.md#asset_index_version).`embedding_model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-032 | [asset_knowledge](dictionary/asset.md#asset_knowledge).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-033 | [asset_knowledge](dictionary/asset.md#asset_knowledge).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-003 | [asset_library](dictionary/asset.md#asset_library).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-004 | [asset_library](dictionary/asset.md#asset_library).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-047 | [asset_migration_record](dictionary/asset.md#asset_migration_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-048 | [asset_migration_record](dictionary/asset.md#asset_migration_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-147 | [asset_model_access_policy](dictionary/asset.md#asset_model_access_policy).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-148 | [asset_model_access_policy](dictionary/asset.md#asset_model_access_policy).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-281 | [asset_model_access_policy](dictionary/asset.md#asset_model_access_policy).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-302 | [asset_model_access_policy](dictionary/asset.md#asset_model_access_policy).`budget_policy_ref` | [account_business_policy](dictionary/account.md#account_business_policy).`policy_id` | 0..N:1 |
| REL-138 | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-139 | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-128 | [asset_outbox_event](dictionary/asset.md#asset_outbox_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-129 | [asset_outbox_event](dictionary/asset.md#asset_outbox_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-130 | [asset_outbox_event](dictionary/asset.md#asset_outbox_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-359 | [asset_outbox_event](dictionary/asset.md#asset_outbox_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-023 | [asset_parse_task](dictionary/asset.md#asset_parse_task).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-024 | [asset_parse_task](dictionary/asset.md#asset_parse_task).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-026 | [asset_stage_cache](dictionary/asset.md#asset_stage_cache).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-027 | [asset_stage_cache](dictionary/asset.md#asset_stage_cache).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-261 | [asset_stage_cache](dictionary/asset.md#asset_stage_cache).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-262 | [asset_stage_cache](dictionary/asset.md#asset_stage_cache).`prompt_version_id` | [ai_prompt_version](dictionary/ai.md#ai_prompt_version).`prompt_version_id` | N:1 |
| REL-125 | [asset_workflow_approval](dictionary/asset.md#asset_workflow_approval).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-126 | [asset_workflow_approval](dictionary/asset.md#asset_workflow_approval).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-127 | [asset_workflow_approval](dictionary/asset.md#asset_workflow_approval).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-358 | [asset_workflow_approval](dictionary/asset.md#asset_workflow_approval).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-119 | [asset_workflow_attempt](dictionary/asset.md#asset_workflow_attempt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-120 | [asset_workflow_attempt](dictionary/asset.md#asset_workflow_attempt).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-121 | [asset_workflow_attempt](dictionary/asset.md#asset_workflow_attempt).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-356 | [asset_workflow_attempt](dictionary/asset.md#asset_workflow_attempt).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-122 | [asset_workflow_event](dictionary/asset.md#asset_workflow_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-123 | [asset_workflow_event](dictionary/asset.md#asset_workflow_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-124 | [asset_workflow_event](dictionary/asset.md#asset_workflow_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-357 | [asset_workflow_event](dictionary/asset.md#asset_workflow_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-113 | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-114 | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-115 | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-278 | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`workflow_version_id` | [ai_workflow_definition](dictionary/ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-354 | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-411 | [asset_workflow_run](dictionary/asset.md#asset_workflow_run).`private_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-116 | [asset_workflow_step](dictionary/asset.md#asset_workflow_step).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-117 | [asset_workflow_step](dictionary/asset.md#asset_workflow_step).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-118 | [asset_workflow_step](dictionary/asset.md#asset_workflow_step).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-279 | [asset_workflow_step](dictionary/asset.md#asset_workflow_step).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-355 | [asset_workflow_step](dictionary/asset.md#asset_workflow_step).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-172 | [conversation_alert_record](dictionary/conversation.md#conversation_alert_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-173 | [conversation_alert_record](dictionary/conversation.md#conversation_alert_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-174 | [conversation_alert_record](dictionary/conversation.md#conversation_alert_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-371 | [conversation_alert_record](dictionary/conversation.md#conversation_alert_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-166 | [conversation_audit_record](dictionary/conversation.md#conversation_audit_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-167 | [conversation_audit_record](dictionary/conversation.md#conversation_audit_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-168 | [conversation_audit_record](dictionary/conversation.md#conversation_audit_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-282 | [conversation_audit_record](dictionary/conversation.md#conversation_audit_record).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-369 | [conversation_audit_record](dictionary/conversation.md#conversation_audit_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-389 | [conversation_configuration_binding](dictionary/conversation.md#conversation_configuration_binding).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-390 | [conversation_configuration_binding](dictionary/conversation.md#conversation_configuration_binding).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-391 | [conversation_configuration_binding](dictionary/conversation.md#conversation_configuration_binding).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-392 | [conversation_configuration_binding](dictionary/conversation.md#conversation_configuration_binding).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-393 | [conversation_configuration_binding](dictionary/conversation.md#conversation_configuration_binding).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-384 | [conversation_configuration_version](dictionary/conversation.md#conversation_configuration_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-385 | [conversation_configuration_version](dictionary/conversation.md#conversation_configuration_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-386 | [conversation_configuration_version](dictionary/conversation.md#conversation_configuration_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-387 | [conversation_configuration_version](dictionary/conversation.md#conversation_configuration_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-388 | [conversation_configuration_version](dictionary/conversation.md#conversation_configuration_version).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-395 | [conversation_conversation](dictionary/conversation.md#conversation_conversation).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-396 | [conversation_conversation](dictionary/conversation.md#conversation_conversation).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-397 | [conversation_conversation](dictionary/conversation.md#conversation_conversation).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-414 | [conversation_conversation](dictionary/conversation.md#conversation_conversation).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-415 | [conversation_conversation](dictionary/conversation.md#conversation_conversation).`owner_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-403 | [conversation_conversation_message](dictionary/conversation.md#conversation_conversation_message).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-404 | [conversation_conversation_message](dictionary/conversation.md#conversation_conversation_message).`owner_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-405 | [conversation_conversation_message](dictionary/conversation.md#conversation_conversation_message).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-406 | [conversation_conversation_message](dictionary/conversation.md#conversation_conversation_message).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-407 | [conversation_conversation_message](dictionary/conversation.md#conversation_conversation_message).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-398 | [conversation_conversation_turn](dictionary/conversation.md#conversation_conversation_turn).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-399 | [conversation_conversation_turn](dictionary/conversation.md#conversation_conversation_turn).`owner_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-400 | [conversation_conversation_turn](dictionary/conversation.md#conversation_conversation_turn).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-401 | [conversation_conversation_turn](dictionary/conversation.md#conversation_conversation_turn).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-402 | [conversation_conversation_turn](dictionary/conversation.md#conversation_conversation_turn).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-169 | [conversation_dead_letter](dictionary/conversation.md#conversation_dead_letter).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-170 | [conversation_dead_letter](dictionary/conversation.md#conversation_dead_letter).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-171 | [conversation_dead_letter](dictionary/conversation.md#conversation_dead_letter).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-370 | [conversation_dead_letter](dictionary/conversation.md#conversation_dead_letter).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-132 | [conversation_idempotency_record](dictionary/conversation.md#conversation_idempotency_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-131 | [conversation_inbox_receipt](dictionary/conversation.md#conversation_inbox_receipt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-128 | [conversation_outbox_event](dictionary/conversation.md#conversation_outbox_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-129 | [conversation_outbox_event](dictionary/conversation.md#conversation_outbox_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-130 | [conversation_outbox_event](dictionary/conversation.md#conversation_outbox_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-359 | [conversation_outbox_event](dictionary/conversation.md#conversation_outbox_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-125 | [conversation_workflow_approval](dictionary/conversation.md#conversation_workflow_approval).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-126 | [conversation_workflow_approval](dictionary/conversation.md#conversation_workflow_approval).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-127 | [conversation_workflow_approval](dictionary/conversation.md#conversation_workflow_approval).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-358 | [conversation_workflow_approval](dictionary/conversation.md#conversation_workflow_approval).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-119 | [conversation_workflow_attempt](dictionary/conversation.md#conversation_workflow_attempt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-120 | [conversation_workflow_attempt](dictionary/conversation.md#conversation_workflow_attempt).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-121 | [conversation_workflow_attempt](dictionary/conversation.md#conversation_workflow_attempt).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-356 | [conversation_workflow_attempt](dictionary/conversation.md#conversation_workflow_attempt).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-122 | [conversation_workflow_event](dictionary/conversation.md#conversation_workflow_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-123 | [conversation_workflow_event](dictionary/conversation.md#conversation_workflow_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-124 | [conversation_workflow_event](dictionary/conversation.md#conversation_workflow_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-357 | [conversation_workflow_event](dictionary/conversation.md#conversation_workflow_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-113 | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-114 | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-115 | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-278 | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`workflow_version_id` | [ai_workflow_definition](dictionary/ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-354 | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-411 | [conversation_workflow_run](dictionary/conversation.md#conversation_workflow_run).`private_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-116 | [conversation_workflow_step](dictionary/conversation.md#conversation_workflow_step).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-117 | [conversation_workflow_step](dictionary/conversation.md#conversation_workflow_step).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-118 | [conversation_workflow_step](dictionary/conversation.md#conversation_workflow_step).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-279 | [conversation_workflow_step](dictionary/conversation.md#conversation_workflow_step).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-355 | [conversation_workflow_step](dictionary/conversation.md#conversation_workflow_step).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-172 | [distribution_alert_record](dictionary/distribution.md#distribution_alert_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-173 | [distribution_alert_record](dictionary/distribution.md#distribution_alert_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-174 | [distribution_alert_record](dictionary/distribution.md#distribution_alert_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-371 | [distribution_alert_record](dictionary/distribution.md#distribution_alert_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-166 | [distribution_audit_record](dictionary/distribution.md#distribution_audit_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-167 | [distribution_audit_record](dictionary/distribution.md#distribution_audit_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-168 | [distribution_audit_record](dictionary/distribution.md#distribution_audit_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-282 | [distribution_audit_record](dictionary/distribution.md#distribution_audit_record).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-369 | [distribution_audit_record](dictionary/distribution.md#distribution_audit_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-389 | [distribution_configuration_binding](dictionary/distribution.md#distribution_configuration_binding).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-390 | [distribution_configuration_binding](dictionary/distribution.md#distribution_configuration_binding).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-391 | [distribution_configuration_binding](dictionary/distribution.md#distribution_configuration_binding).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-392 | [distribution_configuration_binding](dictionary/distribution.md#distribution_configuration_binding).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-393 | [distribution_configuration_binding](dictionary/distribution.md#distribution_configuration_binding).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-384 | [distribution_configuration_version](dictionary/distribution.md#distribution_configuration_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-385 | [distribution_configuration_version](dictionary/distribution.md#distribution_configuration_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-386 | [distribution_configuration_version](dictionary/distribution.md#distribution_configuration_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-387 | [distribution_configuration_version](dictionary/distribution.md#distribution_configuration_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-388 | [distribution_configuration_version](dictionary/distribution.md#distribution_configuration_version).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-432 | [distribution_credential_version](dictionary/distribution.md#distribution_credential_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-169 | [distribution_dead_letter](dictionary/distribution.md#distribution_dead_letter).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-170 | [distribution_dead_letter](dictionary/distribution.md#distribution_dead_letter).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-171 | [distribution_dead_letter](dictionary/distribution.md#distribution_dead_letter).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-370 | [distribution_dead_letter](dictionary/distribution.md#distribution_dead_letter).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-132 | [distribution_idempotency_record](dictionary/distribution.md#distribution_idempotency_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-131 | [distribution_inbox_receipt](dictionary/distribution.md#distribution_inbox_receipt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-128 | [distribution_outbox_event](dictionary/distribution.md#distribution_outbox_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-129 | [distribution_outbox_event](dictionary/distribution.md#distribution_outbox_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-130 | [distribution_outbox_event](dictionary/distribution.md#distribution_outbox_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-359 | [distribution_outbox_event](dictionary/distribution.md#distribution_outbox_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-074 | [distribution_platform_account](dictionary/distribution.md#distribution_platform_account).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-075 | [distribution_platform_account](dictionary/distribution.md#distribution_platform_account).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-076 | [distribution_platform_account](dictionary/distribution.md#distribution_platform_account).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-343 | [distribution_platform_account](dictionary/distribution.md#distribution_platform_account).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-156 | [distribution_publish_receipt](dictionary/distribution.md#distribution_publish_receipt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-157 | [distribution_publish_receipt](dictionary/distribution.md#distribution_publish_receipt).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-158 | [distribution_publish_receipt](dictionary/distribution.md#distribution_publish_receipt).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-366 | [distribution_publish_receipt](dictionary/distribution.md#distribution_publish_receipt).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-077 | [distribution_publish_task](dictionary/distribution.md#distribution_publish_task).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-078 | [distribution_publish_task](dictionary/distribution.md#distribution_publish_task).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-079 | [distribution_publish_task](dictionary/distribution.md#distribution_publish_task).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-230 | [distribution_publish_task](dictionary/distribution.md#distribution_publish_task).`artifact_id` | [asset_artifact](dictionary/asset.md#asset_artifact).`artifact_id` | N:1 |
| REL-231 | [distribution_publish_task](dictionary/distribution.md#distribution_publish_task).`script_revision_ref` | [plan_script_revision](dictionary/plan.md#plan_script_revision).`script_revision_id` | N:1 |
| REL-344 | [distribution_publish_task](dictionary/distribution.md#distribution_publish_task).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-125 | [distribution_workflow_approval](dictionary/distribution.md#distribution_workflow_approval).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-126 | [distribution_workflow_approval](dictionary/distribution.md#distribution_workflow_approval).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-127 | [distribution_workflow_approval](dictionary/distribution.md#distribution_workflow_approval).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-358 | [distribution_workflow_approval](dictionary/distribution.md#distribution_workflow_approval).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-119 | [distribution_workflow_attempt](dictionary/distribution.md#distribution_workflow_attempt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-120 | [distribution_workflow_attempt](dictionary/distribution.md#distribution_workflow_attempt).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-121 | [distribution_workflow_attempt](dictionary/distribution.md#distribution_workflow_attempt).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-356 | [distribution_workflow_attempt](dictionary/distribution.md#distribution_workflow_attempt).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-122 | [distribution_workflow_event](dictionary/distribution.md#distribution_workflow_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-123 | [distribution_workflow_event](dictionary/distribution.md#distribution_workflow_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-124 | [distribution_workflow_event](dictionary/distribution.md#distribution_workflow_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-357 | [distribution_workflow_event](dictionary/distribution.md#distribution_workflow_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-113 | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-114 | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-115 | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-278 | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`workflow_version_id` | [ai_workflow_definition](dictionary/ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-354 | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-411 | [distribution_workflow_run](dictionary/distribution.md#distribution_workflow_run).`private_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-116 | [distribution_workflow_step](dictionary/distribution.md#distribution_workflow_step).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-117 | [distribution_workflow_step](dictionary/distribution.md#distribution_workflow_step).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-118 | [distribution_workflow_step](dictionary/distribution.md#distribution_workflow_step).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-279 | [distribution_workflow_step](dictionary/distribution.md#distribution_workflow_step).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-355 | [distribution_workflow_step](dictionary/distribution.md#distribution_workflow_step).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-172 | [insight_alert_record](dictionary/insight.md#insight_alert_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-173 | [insight_alert_record](dictionary/insight.md#insight_alert_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-174 | [insight_alert_record](dictionary/insight.md#insight_alert_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-371 | [insight_alert_record](dictionary/insight.md#insight_alert_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-166 | [insight_audit_record](dictionary/insight.md#insight_audit_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-167 | [insight_audit_record](dictionary/insight.md#insight_audit_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-168 | [insight_audit_record](dictionary/insight.md#insight_audit_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-282 | [insight_audit_record](dictionary/insight.md#insight_audit_record).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-369 | [insight_audit_record](dictionary/insight.md#insight_audit_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-389 | [insight_configuration_binding](dictionary/insight.md#insight_configuration_binding).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-390 | [insight_configuration_binding](dictionary/insight.md#insight_configuration_binding).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-391 | [insight_configuration_binding](dictionary/insight.md#insight_configuration_binding).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-392 | [insight_configuration_binding](dictionary/insight.md#insight_configuration_binding).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-393 | [insight_configuration_binding](dictionary/insight.md#insight_configuration_binding).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-384 | [insight_configuration_version](dictionary/insight.md#insight_configuration_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-385 | [insight_configuration_version](dictionary/insight.md#insight_configuration_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-386 | [insight_configuration_version](dictionary/insight.md#insight_configuration_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-387 | [insight_configuration_version](dictionary/insight.md#insight_configuration_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-388 | [insight_configuration_version](dictionary/insight.md#insight_configuration_version).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-080 | [insight_data_import](dictionary/insight.md#insight_data_import).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-081 | [insight_data_import](dictionary/insight.md#insight_data_import).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-082 | [insight_data_import](dictionary/insight.md#insight_data_import).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-236 | [insight_data_import](dictionary/insight.md#insight_data_import).`source_account_ref` | [distribution_platform_account](dictionary/distribution.md#distribution_platform_account).`pa_id` | N:1 |
| REL-345 | [insight_data_import](dictionary/insight.md#insight_data_import).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-169 | [insight_dead_letter](dictionary/insight.md#insight_dead_letter).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-170 | [insight_dead_letter](dictionary/insight.md#insight_dead_letter).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-171 | [insight_dead_letter](dictionary/insight.md#insight_dead_letter).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-370 | [insight_dead_letter](dictionary/insight.md#insight_dead_letter).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-092 | [insight_event](dictionary/insight.md#insight_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-093 | [insight_event](dictionary/insight.md#insight_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-094 | [insight_event](dictionary/insight.md#insight_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-349 | [insight_event](dictionary/insight.md#insight_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-132 | [insight_idempotency_record](dictionary/insight.md#insight_idempotency_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-162 | [insight_import_row_error](dictionary/insight.md#insight_import_row_error).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-163 | [insight_import_row_error](dictionary/insight.md#insight_import_row_error).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-164 | [insight_import_row_error](dictionary/insight.md#insight_import_row_error).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-368 | [insight_import_row_error](dictionary/insight.md#insight_import_row_error).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-131 | [insight_inbox_receipt](dictionary/insight.md#insight_inbox_receipt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-089 | [insight_iteration_suggestion](dictionary/insight.md#insight_iteration_suggestion).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-090 | [insight_iteration_suggestion](dictionary/insight.md#insight_iteration_suggestion).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-091 | [insight_iteration_suggestion](dictionary/insight.md#insight_iteration_suggestion).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-239 | [insight_iteration_suggestion](dictionary/insight.md#insight_iteration_suggestion).`applied_plan_id` | [plan_plan](dictionary/plan.md#plan_plan).`plan_id` | N:1 |
| REL-348 | [insight_iteration_suggestion](dictionary/insight.md#insight_iteration_suggestion).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-451 | [insight_market_budget](dictionary/insight.md#insight_market_budget).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-440 | [insight_market_call](dictionary/insight.md#insight_market_call).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-441 | [insight_market_call](dictionary/insight.md#insight_market_call).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-442 | [insight_market_call](dictionary/insight.md#insight_market_call).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-443 | [insight_market_call](dictionary/insight.md#insight_market_call).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-445 | [insight_market_evidence](dictionary/insight.md#insight_market_evidence).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-446 | [insight_market_evidence](dictionary/insight.md#insight_market_evidence).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-447 | [insight_market_evidence](dictionary/insight.md#insight_market_evidence).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-448 | [insight_market_evidence](dictionary/insight.md#insight_market_evidence).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-434 | [insight_market_query](dictionary/insight.md#insight_market_query).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-435 | [insight_market_query](dictionary/insight.md#insight_market_query).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-436 | [insight_market_query](dictionary/insight.md#insight_market_query).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-437 | [insight_market_query](dictionary/insight.md#insight_market_query).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-438 | [insight_market_query](dictionary/insight.md#insight_market_query).`actor_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-159 | [insight_metric_observation](dictionary/insight.md#insight_metric_observation).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-160 | [insight_metric_observation](dictionary/insight.md#insight_metric_observation).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-161 | [insight_metric_observation](dictionary/insight.md#insight_metric_observation).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-235 | [insight_metric_observation](dictionary/insight.md#insight_metric_observation).`platform_account_ref` | [distribution_platform_account](dictionary/distribution.md#distribution_platform_account).`pa_id` | N:1 |
| REL-240 | [insight_metric_observation](dictionary/insight.md#insight_metric_observation).`content_id` | [plan_content_item](dictionary/plan.md#plan_content_item).`content_id` | N:1 |
| REL-367 | [insight_metric_observation](dictionary/insight.md#insight_metric_observation).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-128 | [insight_outbox_event](dictionary/insight.md#insight_outbox_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-129 | [insight_outbox_event](dictionary/insight.md#insight_outbox_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-130 | [insight_outbox_event](dictionary/insight.md#insight_outbox_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-359 | [insight_outbox_event](dictionary/insight.md#insight_outbox_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-086 | [insight_report](dictionary/insight.md#insight_report).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-087 | [insight_report](dictionary/insight.md#insight_report).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-088 | [insight_report](dictionary/insight.md#insight_report).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-272 | [insight_report](dictionary/insight.md#insight_report).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-273 | [insight_report](dictionary/insight.md#insight_report).`prompt_version_id` | [ai_prompt_version](dictionary/ai.md#ai_prompt_version).`prompt_version_id` | N:1 |
| REL-274 | [insight_report](dictionary/insight.md#insight_report).`workflow_version_id` | [ai_workflow_definition](dictionary/ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-347 | [insight_report](dictionary/insight.md#insight_report).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-083 | [insight_sync_task](dictionary/insight.md#insight_sync_task).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-084 | [insight_sync_task](dictionary/insight.md#insight_sync_task).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-085 | [insight_sync_task](dictionary/insight.md#insight_sync_task).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-234 | [insight_sync_task](dictionary/insight.md#insight_sync_task).`platform_account_ref` | [distribution_platform_account](dictionary/distribution.md#distribution_platform_account).`pa_id` | N:1 |
| REL-346 | [insight_sync_task](dictionary/insight.md#insight_sync_task).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-125 | [insight_workflow_approval](dictionary/insight.md#insight_workflow_approval).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-126 | [insight_workflow_approval](dictionary/insight.md#insight_workflow_approval).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-127 | [insight_workflow_approval](dictionary/insight.md#insight_workflow_approval).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-358 | [insight_workflow_approval](dictionary/insight.md#insight_workflow_approval).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-119 | [insight_workflow_attempt](dictionary/insight.md#insight_workflow_attempt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-120 | [insight_workflow_attempt](dictionary/insight.md#insight_workflow_attempt).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-121 | [insight_workflow_attempt](dictionary/insight.md#insight_workflow_attempt).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-356 | [insight_workflow_attempt](dictionary/insight.md#insight_workflow_attempt).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-122 | [insight_workflow_event](dictionary/insight.md#insight_workflow_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-123 | [insight_workflow_event](dictionary/insight.md#insight_workflow_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-124 | [insight_workflow_event](dictionary/insight.md#insight_workflow_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-357 | [insight_workflow_event](dictionary/insight.md#insight_workflow_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-113 | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-114 | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-115 | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-278 | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`workflow_version_id` | [ai_workflow_definition](dictionary/ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-354 | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-411 | [insight_workflow_run](dictionary/insight.md#insight_workflow_run).`private_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-116 | [insight_workflow_step](dictionary/insight.md#insight_workflow_step).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-117 | [insight_workflow_step](dictionary/insight.md#insight_workflow_step).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-118 | [insight_workflow_step](dictionary/insight.md#insight_workflow_step).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-279 | [insight_workflow_step](dictionary/insight.md#insight_workflow_step).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-355 | [insight_workflow_step](dictionary/insight.md#insight_workflow_step).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-172 | [plan_alert_record](dictionary/plan.md#plan_alert_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-173 | [plan_alert_record](dictionary/plan.md#plan_alert_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-174 | [plan_alert_record](dictionary/plan.md#plan_alert_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-371 | [plan_alert_record](dictionary/plan.md#plan_alert_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-166 | [plan_audit_record](dictionary/plan.md#plan_audit_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-167 | [plan_audit_record](dictionary/plan.md#plan_audit_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-168 | [plan_audit_record](dictionary/plan.md#plan_audit_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-282 | [plan_audit_record](dictionary/plan.md#plan_audit_record).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-369 | [plan_audit_record](dictionary/plan.md#plan_audit_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-389 | [plan_configuration_binding](dictionary/plan.md#plan_configuration_binding).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-390 | [plan_configuration_binding](dictionary/plan.md#plan_configuration_binding).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-391 | [plan_configuration_binding](dictionary/plan.md#plan_configuration_binding).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-392 | [plan_configuration_binding](dictionary/plan.md#plan_configuration_binding).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-393 | [plan_configuration_binding](dictionary/plan.md#plan_configuration_binding).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-384 | [plan_configuration_version](dictionary/plan.md#plan_configuration_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-385 | [plan_configuration_version](dictionary/plan.md#plan_configuration_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-386 | [plan_configuration_version](dictionary/plan.md#plan_configuration_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-387 | [plan_configuration_version](dictionary/plan.md#plan_configuration_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-388 | [plan_configuration_version](dictionary/plan.md#plan_configuration_version).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-059 | [plan_content_item](dictionary/plan.md#plan_content_item).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-060 | [plan_content_item](dictionary/plan.md#plan_content_item).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-061 | [plan_content_item](dictionary/plan.md#plan_content_item).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-338 | [plan_content_item](dictionary/plan.md#plan_content_item).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-169 | [plan_dead_letter](dictionary/plan.md#plan_dead_letter).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-170 | [plan_dead_letter](dictionary/plan.md#plan_dead_letter).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-171 | [plan_dead_letter](dictionary/plan.md#plan_dead_letter).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-370 | [plan_dead_letter](dictionary/plan.md#plan_dead_letter).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-132 | [plan_idempotency_record](dictionary/plan.md#plan_idempotency_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-131 | [plan_inbox_receipt](dictionary/plan.md#plan_inbox_receipt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-128 | [plan_outbox_event](dictionary/plan.md#plan_outbox_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-129 | [plan_outbox_event](dictionary/plan.md#plan_outbox_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-130 | [plan_outbox_event](dictionary/plan.md#plan_outbox_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-359 | [plan_outbox_event](dictionary/plan.md#plan_outbox_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-056 | [plan_plan](dictionary/plan.md#plan_plan).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-057 | [plan_plan](dictionary/plan.md#plan_plan).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-058 | [plan_plan](dictionary/plan.md#plan_plan).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-265 | [plan_plan](dictionary/plan.md#plan_plan).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-266 | [plan_plan](dictionary/plan.md#plan_plan).`prompt_version_id` | [ai_prompt_version](dictionary/ai.md#ai_prompt_version).`prompt_version_id` | N:1 |
| REL-267 | [plan_plan](dictionary/plan.md#plan_plan).`workflow_version_id` | [ai_workflow_definition](dictionary/ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-337 | [plan_plan](dictionary/plan.md#plan_plan).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-110 | [plan_script_revision](dictionary/plan.md#plan_script_revision).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-111 | [plan_script_revision](dictionary/plan.md#plan_script_revision).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-112 | [plan_script_revision](dictionary/plan.md#plan_script_revision).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-353 | [plan_script_revision](dictionary/plan.md#plan_script_revision).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-125 | [plan_workflow_approval](dictionary/plan.md#plan_workflow_approval).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-126 | [plan_workflow_approval](dictionary/plan.md#plan_workflow_approval).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-127 | [plan_workflow_approval](dictionary/plan.md#plan_workflow_approval).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-358 | [plan_workflow_approval](dictionary/plan.md#plan_workflow_approval).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-119 | [plan_workflow_attempt](dictionary/plan.md#plan_workflow_attempt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-120 | [plan_workflow_attempt](dictionary/plan.md#plan_workflow_attempt).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-121 | [plan_workflow_attempt](dictionary/plan.md#plan_workflow_attempt).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-356 | [plan_workflow_attempt](dictionary/plan.md#plan_workflow_attempt).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-122 | [plan_workflow_event](dictionary/plan.md#plan_workflow_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-123 | [plan_workflow_event](dictionary/plan.md#plan_workflow_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-124 | [plan_workflow_event](dictionary/plan.md#plan_workflow_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-357 | [plan_workflow_event](dictionary/plan.md#plan_workflow_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-113 | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-114 | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-115 | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-278 | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`workflow_version_id` | [ai_workflow_definition](dictionary/ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-354 | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-411 | [plan_workflow_run](dictionary/plan.md#plan_workflow_run).`private_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-116 | [plan_workflow_step](dictionary/plan.md#plan_workflow_step).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-117 | [plan_workflow_step](dictionary/plan.md#plan_workflow_step).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-118 | [plan_workflow_step](dictionary/plan.md#plan_workflow_step).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-279 | [plan_workflow_step](dictionary/plan.md#plan_workflow_step).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-355 | [plan_workflow_step](dictionary/plan.md#plan_workflow_step).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-172 | [production_alert_record](dictionary/production.md#production_alert_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-173 | [production_alert_record](dictionary/production.md#production_alert_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-174 | [production_alert_record](dictionary/production.md#production_alert_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-371 | [production_alert_record](dictionary/production.md#production_alert_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-166 | [production_audit_record](dictionary/production.md#production_audit_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-167 | [production_audit_record](dictionary/production.md#production_audit_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-168 | [production_audit_record](dictionary/production.md#production_audit_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-282 | [production_audit_record](dictionary/production.md#production_audit_record).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-369 | [production_audit_record](dictionary/production.md#production_audit_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-389 | [production_configuration_binding](dictionary/production.md#production_configuration_binding).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-390 | [production_configuration_binding](dictionary/production.md#production_configuration_binding).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-391 | [production_configuration_binding](dictionary/production.md#production_configuration_binding).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-392 | [production_configuration_binding](dictionary/production.md#production_configuration_binding).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-393 | [production_configuration_binding](dictionary/production.md#production_configuration_binding).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-384 | [production_configuration_version](dictionary/production.md#production_configuration_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-385 | [production_configuration_version](dictionary/production.md#production_configuration_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-386 | [production_configuration_version](dictionary/production.md#production_configuration_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-387 | [production_configuration_version](dictionary/production.md#production_configuration_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-388 | [production_configuration_version](dictionary/production.md#production_configuration_version).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-169 | [production_dead_letter](dictionary/production.md#production_dead_letter).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-170 | [production_dead_letter](dictionary/production.md#production_dead_letter).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-171 | [production_dead_letter](dictionary/production.md#production_dead_letter).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-370 | [production_dead_letter](dictionary/production.md#production_dead_letter).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-065 | [production_edit_version](dictionary/production.md#production_edit_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-066 | [production_edit_version](dictionary/production.md#production_edit_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-067 | [production_edit_version](dictionary/production.md#production_edit_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-227 | [production_edit_version](dictionary/production.md#production_edit_version).`artifact_id` | [asset_artifact](dictionary/asset.md#asset_artifact).`artifact_id` | N:1 |
| REL-340 | [production_edit_version](dictionary/production.md#production_edit_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-062 | [production_generate_task](dictionary/production.md#production_generate_task).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-063 | [production_generate_task](dictionary/production.md#production_generate_task).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-064 | [production_generate_task](dictionary/production.md#production_generate_task).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-224 | [production_generate_task](dictionary/production.md#production_generate_task).`script_revision_ref` | [plan_script_revision](dictionary/plan.md#plan_script_revision).`script_revision_id` | N:1 |
| REL-225 | [production_generate_task](dictionary/production.md#production_generate_task).`points_reservation_id` | [account_points_reservation](dictionary/account.md#account_points_reservation).`reservation_id` | N:1 |
| REL-226 | [production_generate_task](dictionary/production.md#production_generate_task).`artifact_id` | [asset_artifact](dictionary/asset.md#asset_artifact).`artifact_id` | N:1 |
| REL-268 | [production_generate_task](dictionary/production.md#production_generate_task).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-269 | [production_generate_task](dictionary/production.md#production_generate_task).`prompt_version_id` | [ai_prompt_version](dictionary/ai.md#ai_prompt_version).`prompt_version_id` | N:1 |
| REL-270 | [production_generate_task](dictionary/production.md#production_generate_task).`workflow_version_id` | [ai_workflow_definition](dictionary/ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-339 | [production_generate_task](dictionary/production.md#production_generate_task).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-132 | [production_idempotency_record](dictionary/production.md#production_idempotency_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-131 | [production_inbox_receipt](dictionary/production.md#production_inbox_receipt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-128 | [production_outbox_event](dictionary/production.md#production_outbox_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-129 | [production_outbox_event](dictionary/production.md#production_outbox_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-130 | [production_outbox_event](dictionary/production.md#production_outbox_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-359 | [production_outbox_event](dictionary/production.md#production_outbox_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-068 | [production_regen_shot](dictionary/production.md#production_regen_shot).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-069 | [production_regen_shot](dictionary/production.md#production_regen_shot).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-070 | [production_regen_shot](dictionary/production.md#production_regen_shot).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-228 | [production_regen_shot](dictionary/production.md#production_regen_shot).`result_object_id` | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`object_id` | N:1 |
| REL-271 | [production_regen_shot](dictionary/production.md#production_regen_shot).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-341 | [production_regen_shot](dictionary/production.md#production_regen_shot).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-125 | [production_workflow_approval](dictionary/production.md#production_workflow_approval).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-126 | [production_workflow_approval](dictionary/production.md#production_workflow_approval).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-127 | [production_workflow_approval](dictionary/production.md#production_workflow_approval).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-358 | [production_workflow_approval](dictionary/production.md#production_workflow_approval).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-119 | [production_workflow_attempt](dictionary/production.md#production_workflow_attempt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-120 | [production_workflow_attempt](dictionary/production.md#production_workflow_attempt).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-121 | [production_workflow_attempt](dictionary/production.md#production_workflow_attempt).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-356 | [production_workflow_attempt](dictionary/production.md#production_workflow_attempt).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-122 | [production_workflow_event](dictionary/production.md#production_workflow_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-123 | [production_workflow_event](dictionary/production.md#production_workflow_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-124 | [production_workflow_event](dictionary/production.md#production_workflow_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-357 | [production_workflow_event](dictionary/production.md#production_workflow_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-113 | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-114 | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-115 | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-278 | [production_workflow_run](dictionary/production.md#production_workflow_run).`workflow_version_id` | [ai_workflow_definition](dictionary/ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-354 | [production_workflow_run](dictionary/production.md#production_workflow_run).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-411 | [production_workflow_run](dictionary/production.md#production_workflow_run).`private_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-116 | [production_workflow_step](dictionary/production.md#production_workflow_step).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-117 | [production_workflow_step](dictionary/production.md#production_workflow_step).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-118 | [production_workflow_step](dictionary/production.md#production_workflow_step).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-279 | [production_workflow_step](dictionary/production.md#production_workflow_step).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-355 | [production_workflow_step](dictionary/production.md#production_workflow_step).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-172 | [viral_alert_record](dictionary/viral.md#viral_alert_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-173 | [viral_alert_record](dictionary/viral.md#viral_alert_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-174 | [viral_alert_record](dictionary/viral.md#viral_alert_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-371 | [viral_alert_record](dictionary/viral.md#viral_alert_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-166 | [viral_audit_record](dictionary/viral.md#viral_audit_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-167 | [viral_audit_record](dictionary/viral.md#viral_audit_record).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-168 | [viral_audit_record](dictionary/viral.md#viral_audit_record).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-282 | [viral_audit_record](dictionary/viral.md#viral_audit_record).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-369 | [viral_audit_record](dictionary/viral.md#viral_audit_record).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-389 | [viral_configuration_binding](dictionary/viral.md#viral_configuration_binding).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-390 | [viral_configuration_binding](dictionary/viral.md#viral_configuration_binding).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-391 | [viral_configuration_binding](dictionary/viral.md#viral_configuration_binding).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-392 | [viral_configuration_binding](dictionary/viral.md#viral_configuration_binding).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-393 | [viral_configuration_binding](dictionary/viral.md#viral_configuration_binding).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-384 | [viral_configuration_version](dictionary/viral.md#viral_configuration_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | 0..N:1 |
| REL-385 | [viral_configuration_version](dictionary/viral.md#viral_configuration_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | 0..N:1 |
| REL-386 | [viral_configuration_version](dictionary/viral.md#viral_configuration_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | 0..N:1 |
| REL-387 | [viral_configuration_version](dictionary/viral.md#viral_configuration_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-388 | [viral_configuration_version](dictionary/viral.md#viral_configuration_version).`source_operation_id` | [account_admin_operation](dictionary/account.md#account_admin_operation).`operation_id` | 0..N:1 |
| REL-169 | [viral_dead_letter](dictionary/viral.md#viral_dead_letter).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-170 | [viral_dead_letter](dictionary/viral.md#viral_dead_letter).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-171 | [viral_dead_letter](dictionary/viral.md#viral_dead_letter).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-370 | [viral_dead_letter](dictionary/viral.md#viral_dead_letter).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-132 | [viral_idempotency_record](dictionary/viral.md#viral_idempotency_record).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-131 | [viral_inbox_receipt](dictionary/viral.md#viral_inbox_receipt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-128 | [viral_outbox_event](dictionary/viral.md#viral_outbox_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-129 | [viral_outbox_event](dictionary/viral.md#viral_outbox_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-130 | [viral_outbox_event](dictionary/viral.md#viral_outbox_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-359 | [viral_outbox_event](dictionary/viral.md#viral_outbox_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-095 | [viral_viral](dictionary/viral.md#viral_viral).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-096 | [viral_viral](dictionary/viral.md#viral_viral).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-097 | [viral_viral](dictionary/viral.md#viral_viral).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-246 | [viral_viral](dictionary/viral.md#viral_viral).`source_object_id` | [asset_object_manifest](dictionary/asset.md#asset_object_manifest).`object_id` | N:1 |
| REL-350 | [viral_viral](dictionary/viral.md#viral_viral).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-433 | [viral_viral](dictionary/viral.md#viral_viral).`source_evidence_ref` | [insight_market_evidence](dictionary/insight.md#insight_market_evidence).`evidence_id` | N:1 |
| REL-098 | [viral_viral_version](dictionary/viral.md#viral_viral_version).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-099 | [viral_viral_version](dictionary/viral.md#viral_viral_version).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-100 | [viral_viral_version](dictionary/viral.md#viral_viral_version).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-275 | [viral_viral_version](dictionary/viral.md#viral_viral_version).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-276 | [viral_viral_version](dictionary/viral.md#viral_viral_version).`prompt_version_id` | [ai_prompt_version](dictionary/ai.md#ai_prompt_version).`prompt_version_id` | N:1 |
| REL-277 | [viral_viral_version](dictionary/viral.md#viral_viral_version).`workflow_version_id` | [ai_workflow_definition](dictionary/ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-351 | [viral_viral_version](dictionary/viral.md#viral_viral_version).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-101 | [viral_viral_video](dictionary/viral.md#viral_viral_video).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-102 | [viral_viral_video](dictionary/viral.md#viral_viral_video).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-103 | [viral_viral_video](dictionary/viral.md#viral_viral_video).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-244 | [viral_viral_video](dictionary/viral.md#viral_viral_video).`task_id` | [production_generate_task](dictionary/production.md#production_generate_task).`task_id` | N:1 |
| REL-245 | [viral_viral_video](dictionary/viral.md#viral_viral_video).`production_run_ref` | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`run_id` | N:1 |
| REL-352 | [viral_viral_video](dictionary/viral.md#viral_viral_video).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | N:1 |
| REL-125 | [viral_workflow_approval](dictionary/viral.md#viral_workflow_approval).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-126 | [viral_workflow_approval](dictionary/viral.md#viral_workflow_approval).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-127 | [viral_workflow_approval](dictionary/viral.md#viral_workflow_approval).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-358 | [viral_workflow_approval](dictionary/viral.md#viral_workflow_approval).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-119 | [viral_workflow_attempt](dictionary/viral.md#viral_workflow_attempt).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-120 | [viral_workflow_attempt](dictionary/viral.md#viral_workflow_attempt).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-121 | [viral_workflow_attempt](dictionary/viral.md#viral_workflow_attempt).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-356 | [viral_workflow_attempt](dictionary/viral.md#viral_workflow_attempt).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-122 | [viral_workflow_event](dictionary/viral.md#viral_workflow_event).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-123 | [viral_workflow_event](dictionary/viral.md#viral_workflow_event).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-124 | [viral_workflow_event](dictionary/viral.md#viral_workflow_event).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-357 | [viral_workflow_event](dictionary/viral.md#viral_workflow_event).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-113 | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-114 | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-115 | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-278 | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`workflow_version_id` | [ai_workflow_definition](dictionary/ai.md#ai_workflow_definition).`workflow_version_id` | N:1 |
| REL-354 | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |
| REL-411 | [viral_workflow_run](dictionary/viral.md#viral_workflow_run).`private_account_id` | [account_account](dictionary/account.md#account_account).`account_id` | N:1 |
| REL-116 | [viral_workflow_step](dictionary/viral.md#viral_workflow_step).`tenant_id` | [account_tenant](dictionary/account.md#account_tenant).`tenant_id` | N:1 |
| REL-117 | [viral_workflow_step](dictionary/viral.md#viral_workflow_step).`tenant_id, workspace_id` | [account_workspace](dictionary/account.md#account_workspace).`tenant_id, workspace_id` | N:1 |
| REL-118 | [viral_workflow_step](dictionary/viral.md#viral_workflow_step).`tenant_id, library_id` | [asset_library](dictionary/asset.md#asset_library).`tenant_id, library_id` | N:1 |
| REL-279 | [viral_workflow_step](dictionary/viral.md#viral_workflow_step).`model_version_id` | [ai_model_version](dictionary/ai.md#ai_model_version).`model_version_id` | N:1 |
| REL-355 | [viral_workflow_step](dictionary/viral.md#viral_workflow_step).`tenant_id, library_id, business_node_id` | [asset_business_node](dictionary/asset.md#asset_business_node).`tenant_id, library_id, node_id` | 0..N:1 |

## 5. 完整449条定义级关系（追溯）

模板名不是实际schema，须按同owner实例展开；不创建名为“模块模板”的库。REL-107/108只涉及导入预留位置。定义数量不与物理实例数混算。

| 关系ID | 子表/模板及列 | 父表/模板及列 | 类型 | 基数 |
| --- | --- | --- | --- | --- |
| REL-001 | sparkrise.asset_brand_profile (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-002 | sparkrise.asset_brand_profile (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-003 | sparkrise.asset_library (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-004 | sparkrise.asset_library (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-005 | sparkrise.account_role_capability (tenant_id) | sparkrise.account_tenant (tenant_id) | FK | N:1 |
| REL-006 | sparkrise.account_points_account (tenant_id) | sparkrise.account_tenant (tenant_id) | FK | N:1 |
| REL-007 | sparkrise.account_points_account (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | FK | N:1 |
| REL-008 | sparkrise.account_billing_record (tenant_id) | sparkrise.account_tenant (tenant_id) | FK | N:1 |
| REL-009 | sparkrise.account_billing_record (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | FK | N:1 |
| REL-010 | sparkrise.account_billing_record (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-011 | sparkrise.account_notification (tenant_id) | sparkrise.account_tenant (tenant_id) | FK | N:1 |
| REL-012 | sparkrise.account_notification (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | FK | N:1 |
| REL-013 | sparkrise.account_notification (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-014 | sparkrise.asset_category (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-015 | sparkrise.asset_category (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-016 | sparkrise.asset_category (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-017 | sparkrise.asset_asset (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-018 | sparkrise.asset_asset (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-019 | sparkrise.asset_asset (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-020 | sparkrise.asset_asset_version (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-021 | sparkrise.asset_asset_version (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-022 | sparkrise.asset_asset_version (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-023 | sparkrise.asset_parse_task (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-024 | sparkrise.asset_parse_task (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-025 | sparkrise.asset_parse_task (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-026 | sparkrise.asset_stage_cache (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-027 | sparkrise.asset_stage_cache (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-028 | sparkrise.asset_stage_cache (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-029 | sparkrise.asset_chunk (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-030 | sparkrise.asset_chunk (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-031 | sparkrise.asset_chunk (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-032 | sparkrise.asset_knowledge (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-033 | sparkrise.asset_knowledge (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-034 | sparkrise.asset_knowledge (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-035 | sparkrise.asset_avatar (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-036 | sparkrise.asset_avatar (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-037 | sparkrise.asset_avatar (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-038 | sparkrise.asset_artifact (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-039 | sparkrise.asset_artifact (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-040 | sparkrise.asset_artifact (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-041 | sparkrise.asset_custom_field_def (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-042 | sparkrise.asset_custom_field_def (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-043 | sparkrise.asset_custom_field_def (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-044 | sparkrise.asset_custom_field_value (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-045 | sparkrise.asset_custom_field_value (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-046 | sparkrise.asset_custom_field_value (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-047 | sparkrise.asset_migration_record (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-048 | sparkrise.asset_migration_record (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-049 | sparkrise.asset_migration_record (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-050 | sparkrise.asset_export_file (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-051 | sparkrise.asset_export_file (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-052 | sparkrise.asset_export_file (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-053 | sparkrise.asset_export_record (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-054 | sparkrise.asset_export_record (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-055 | sparkrise.asset_export_record (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-056 | sparkrise.plan_plan (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-057 | sparkrise.plan_plan (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-058 | sparkrise.plan_plan (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-059 | sparkrise.plan_content_item (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-060 | sparkrise.plan_content_item (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-061 | sparkrise.plan_content_item (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-062 | sparkrise.production_generate_task (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-063 | sparkrise.production_generate_task (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-064 | sparkrise.production_generate_task (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-065 | sparkrise.production_edit_version (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-066 | sparkrise.production_edit_version (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-067 | sparkrise.production_edit_version (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-068 | sparkrise.production_regen_shot (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-069 | sparkrise.production_regen_shot (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-070 | sparkrise.production_regen_shot (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-071 | sparkrise.asset_ai_label_record (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-072 | sparkrise.asset_ai_label_record (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-073 | sparkrise.asset_ai_label_record (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-074 | sparkrise.distribution_platform_account (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-075 | sparkrise.distribution_platform_account (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-076 | sparkrise.distribution_platform_account (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-077 | sparkrise.distribution_publish_task (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-078 | sparkrise.distribution_publish_task (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-079 | sparkrise.distribution_publish_task (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-080 | sparkrise.insight_data_import (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-081 | sparkrise.insight_data_import (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-082 | sparkrise.insight_data_import (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-083 | sparkrise.insight_sync_task (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-084 | sparkrise.insight_sync_task (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-085 | sparkrise.insight_sync_task (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-086 | sparkrise.insight_report (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-087 | sparkrise.insight_report (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-088 | sparkrise.insight_report (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-089 | sparkrise.insight_iteration_suggestion (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-090 | sparkrise.insight_iteration_suggestion (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-091 | sparkrise.insight_iteration_suggestion (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-092 | sparkrise.insight_event (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-093 | sparkrise.insight_event (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-094 | sparkrise.insight_event (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-095 | sparkrise.viral_viral (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-096 | sparkrise.viral_viral (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-097 | sparkrise.viral_viral (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-098 | sparkrise.viral_viral_version (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-099 | sparkrise.viral_viral_version (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-100 | sparkrise.viral_viral_version (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-101 | sparkrise.viral_viral_video (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-102 | sparkrise.viral_viral_video (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-103 | sparkrise.viral_viral_video (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-104 | sparkrise.account_workspace (tenant_id) | sparkrise.account_tenant (tenant_id) | FK | N:1 |
| REL-105 | sparkrise.account_membership (tenant_id) | sparkrise.account_tenant (tenant_id) | FK | N:1 |
| REL-106 | sparkrise.account_membership_scope (tenant_id) | sparkrise.account_tenant (tenant_id) | FK | N:1 |
| REL-107 | sparkrise.migration_entity_ownership_map (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-108 | sparkrise.migration_entity_ownership_map (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-109 | sparkrise.account_points_reservation (tenant_id) | sparkrise.account_tenant (tenant_id) | FK | N:1 |
| REL-110 | sparkrise.plan_script_revision (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-111 | sparkrise.plan_script_revision (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-112 | sparkrise.plan_script_revision (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-113 | 模块模板.workflow_run (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-114 | 模块模板.workflow_run (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-115 | 模块模板.workflow_run (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-116 | 模块模板.workflow_step (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-117 | 模块模板.workflow_step (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-118 | 模块模板.workflow_step (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-119 | 模块模板.workflow_attempt (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-120 | 模块模板.workflow_attempt (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-121 | 模块模板.workflow_attempt (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-122 | 模块模板.workflow_event (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-123 | 模块模板.workflow_event (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-124 | 模块模板.workflow_event (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-125 | 模块模板.workflow_approval (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-126 | 模块模板.workflow_approval (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-127 | 模块模板.workflow_approval (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-128 | 模块模板.outbox_event (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-129 | 模块模板.outbox_event (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-130 | 模块模板.outbox_event (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-131 | 模块模板.inbox_receipt (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-132 | 模块模板.idempotency_record (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-133 | sparkrise.asset_asset_license (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-134 | sparkrise.asset_asset_license (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-135 | sparkrise.asset_asset_reference (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-136 | sparkrise.asset_asset_reference (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-137 | sparkrise.asset_asset_reference (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-138 | sparkrise.asset_object_manifest (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-139 | sparkrise.asset_object_manifest (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-140 | sparkrise.asset_object_manifest (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-141 | sparkrise.asset_index_version (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-142 | sparkrise.asset_index_version (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-143 | sparkrise.asset_index_version (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-144 | sparkrise.asset_index_sync_task (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-145 | sparkrise.asset_index_sync_task (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-146 | sparkrise.asset_index_sync_task (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-147 | sparkrise.asset_model_access_policy (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-148 | sparkrise.asset_model_access_policy (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-149 | sparkrise.asset_model_access_policy (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-150 | sparkrise.ai_provider_call (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-151 | sparkrise.ai_provider_call (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-152 | sparkrise.ai_provider_call (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-153 | sparkrise.ai_provider_callback (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-154 | sparkrise.ai_budget_account (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-155 | sparkrise.ai_budget_reservation (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-156 | sparkrise.distribution_publish_receipt (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-157 | sparkrise.distribution_publish_receipt (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-158 | sparkrise.distribution_publish_receipt (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-159 | sparkrise.insight_metric_observation (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-160 | sparkrise.insight_metric_observation (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-161 | sparkrise.insight_metric_observation (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-162 | sparkrise.insight_import_row_error (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-163 | sparkrise.insight_import_row_error (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-164 | sparkrise.insight_import_row_error (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-165 | sparkrise.account_security_audit (tenant_id) | sparkrise.account_tenant (tenant_id) | FK | N:1 |
| REL-166 | 模块模板.audit_record (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-167 | 模块模板.audit_record (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-168 | 模块模板.audit_record (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-169 | 模块模板.dead_letter (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-170 | 模块模板.dead_letter (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-171 | 模块模板.dead_letter (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-172 | 模块模板.alert_record (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-173 | 模块模板.alert_record (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-174 | 模块模板.alert_record (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-175 | sparkrise.ai_provider_cost_entry (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-176 | sparkrise.account_membership (account_id) | sparkrise.account_account (account_id) | FK | N:1 |
| REL-177 | sparkrise.account_membership_scope (tenant_id, membership_id) | sparkrise.account_membership (tenant_id, membership_id) | FK | N:1 |
| REL-178 | sparkrise.account_token_revocation (account_id) | sparkrise.account_account (account_id) | FK | N:1 |
| REL-179 | sparkrise.account_notification (account_id) | sparkrise.account_account (account_id) | FK | N:1 |
| REL-180 | sparkrise.account_billing_record (actor_account_id) | sparkrise.account_account (account_id) | FK | N:1 |
| REL-181 | sparkrise.account_points_reservation (tenant_id, points_account_id) | sparkrise.account_points_account (tenant_id, points_account_id) | FK | N:1 |
| REL-182 | sparkrise.account_billing_record (tenant_id, points_account_id) | sparkrise.account_points_account (tenant_id, points_account_id) | FK | N:1 |
| REL-183 | sparkrise.account_billing_record (tenant_id, reservation_id) | sparkrise.account_points_reservation (tenant_id, reservation_id) | FK | N:1 |
| REL-184 | sparkrise.account_billing_record (tenant_id, origin_bill_id) | sparkrise.account_billing_record (tenant_id, bill_id) | FK | 0..N:1 |
| REL-185 | sparkrise.account_billing_record (pricing_policy_id) | sparkrise.account_business_policy (policy_id) | FK | N:1 |
| REL-187 | sparkrise.asset_category (tenant_id, library_id, parent_id) | sparkrise.asset_category (tenant_id, library_id, category_id) | FK | 0..N:1 |
| REL-188 | sparkrise.asset_asset (tenant_id, library_id, category_id) | sparkrise.asset_category (tenant_id, library_id, category_id) | FK | 0..N:1 |
| REL-190 | sparkrise.asset_asset_version (tenant_id, library_id, asset_id) | sparkrise.asset_asset (tenant_id, library_id, asset_id) | FK | N:1 |
| REL-191 | sparkrise.asset_asset (tenant_id, asset_id, current_version_id) | sparkrise.asset_asset_version (tenant_id, asset_id, version_id) | FK | 0..1:1 |
| REL-192 | sparkrise.asset_asset_version (tenant_id, object_id) | sparkrise.asset_object_manifest (tenant_id, object_id) | FK | N:1 |
| REL-193 | sparkrise.asset_parse_task (tenant_id, library_id, asset_id) | sparkrise.asset_asset (tenant_id, library_id, asset_id) | FK | N:1 |
| REL-194 | sparkrise.asset_stage_cache (tenant_id, asset_uid, asset_version_id) | sparkrise.asset_asset_version (tenant_id, asset_id, version_id) | FK | N:1 |
| REL-195 | sparkrise.asset_chunk (tenant_id, asset_uid, asset_version_id) | sparkrise.asset_asset_version (tenant_id, asset_id, version_id) | FK | 0..N:1 |
| REL-196 | sparkrise.asset_chunk (tenant_id, library_id, knowledge_id) | sparkrise.asset_knowledge (tenant_id, library_id, knowledge_id) | FK | 0..N:1 |
| REL-197 | sparkrise.asset_chunk (tenant_id, index_version_id) | sparkrise.asset_index_version (tenant_id, index_version_id) | FK | N:1 |
| REL-198 | sparkrise.asset_knowledge (tenant_id, object_id) | sparkrise.asset_object_manifest (tenant_id, object_id) | FK | N:1 |
| REL-199 | sparkrise.asset_knowledge (tenant_id, license_evidence_object_id) | sparkrise.asset_object_manifest (tenant_id, object_id) | FK | N:1 |
| REL-200 | sparkrise.asset_avatar (tenant_id, license_evidence_object_id) | sparkrise.asset_object_manifest (tenant_id, object_id) | FK | N:1 |
| REL-201 | sparkrise.asset_artifact (tenant_id, object_id) | sparkrise.asset_object_manifest (tenant_id, object_id) | FK | N:1 |
| REL-202 | sparkrise.asset_artifact (tenant_id, cover_object_id) | sparkrise.asset_object_manifest (tenant_id, object_id) | FK | N:1 |
| REL-203 | sparkrise.asset_export_file (tenant_id, object_id) | sparkrise.asset_object_manifest (tenant_id, object_id) | FK | N:1 |
| REL-204 | sparkrise.asset_ai_label_record (tenant_id, evidence_object_id) | sparkrise.asset_object_manifest (tenant_id, object_id) | FK | N:1 |
| REL-205 | sparkrise.asset_asset_license (tenant_id, evidence_object_id) | sparkrise.asset_object_manifest (tenant_id, object_id) | FK | N:1 |
| REL-206 | sparkrise.asset_artifact (content_id) | sparkrise.plan_content_item (content_id) | LR | N:1 |
| REL-207 | sparkrise.asset_artifact (task_id) | sparkrise.production_generate_task (task_id) | LR | N:1 |
| REL-208 | sparkrise.asset_artifact (edit_version_ref) | sparkrise.production_edit_version (edit_id) | LR | N:1 |
| REL-209 | sparkrise.asset_custom_field_value (tenant_id, library_id, field_id) | sparkrise.asset_custom_field_def (tenant_id, library_id, field_id) | FK | N:1 |
| REL-210 | sparkrise.asset_migration_record (tenant_id, from_library) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-211 | sparkrise.asset_migration_record (tenant_id, to_library) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-212 | sparkrise.asset_export_record (tenant_id, artifact_id) | sparkrise.asset_artifact (tenant_id, artifact_id) | FK | N:1 |
| REL-213 | sparkrise.asset_export_record (tenant_id, export_file_id) | sparkrise.asset_export_file (tenant_id, export_file_id) | FK | N:1 |
| REL-214 | sparkrise.asset_asset_license (tenant_id, workspace_id, asset_version_id) | sparkrise.asset_asset_version (tenant_id, workspace_id, version_id) | FK | N:1 |
| REL-215 | sparkrise.asset_asset_reference (tenant_id, source_version_id) | sparkrise.asset_asset_version (tenant_id, version_id) | FK | 0..N:1 |
| REL-216 | sparkrise.asset_index_sync_task (tenant_id, index_version_id) | sparkrise.asset_index_version (tenant_id, index_version_id) | FK | N:1 |
| REL-217 | sparkrise.plan_content_item (tenant_id, library_id, plan_id) | sparkrise.plan_plan (tenant_id, library_id, plan_id) | FK | N:1 |
| REL-218 | sparkrise.plan_script_revision (tenant_id, library_id, content_id) | sparkrise.plan_content_item (tenant_id, library_id, content_id) | FK | N:1 |
| REL-219 | sparkrise.plan_content_item (tenant_id, content_id, current_script_revision_id) | sparkrise.plan_script_revision (tenant_id, content_id, script_revision_id) | FK | 0..1:1 |
| REL-220 | sparkrise.plan_content_item (tenant_id, content_id, confirmed_script_revision_id) | sparkrise.plan_script_revision (tenant_id, content_id, script_revision_id) | FK | 0..1:1 |
| REL-221 | sparkrise.production_edit_version (tenant_id, library_id, task_id) | sparkrise.production_generate_task (tenant_id, library_id, task_id) | FK | N:1 |
| REL-222 | sparkrise.production_edit_version (tenant_id, task_id, parent_edit_id) | sparkrise.production_edit_version (tenant_id, task_id, edit_id) | FK | 0..N:1 |
| REL-223 | sparkrise.production_regen_shot (tenant_id, edit_id) | sparkrise.production_edit_version (tenant_id, edit_id) | FK | N:1 |
| REL-224 | sparkrise.production_generate_task (script_revision_ref) | sparkrise.plan_script_revision (script_revision_id) | LR | N:1 |
| REL-225 | sparkrise.production_generate_task (points_reservation_id) | sparkrise.account_points_reservation (reservation_id) | LR | N:1 |
| REL-226 | sparkrise.production_generate_task (artifact_id) | sparkrise.asset_artifact (artifact_id) | LR | N:1 |
| REL-227 | sparkrise.production_edit_version (artifact_id) | sparkrise.asset_artifact (artifact_id) | LR | N:1 |
| REL-228 | sparkrise.production_regen_shot (result_object_id) | sparkrise.asset_object_manifest (object_id) | LR | N:1 |
| REL-229 | sparkrise.distribution_publish_task (tenant_id, library_id, platform_account_id) | sparkrise.distribution_platform_account (tenant_id, library_id, pa_id) | FK | N:1 |
| REL-230 | sparkrise.distribution_publish_task (artifact_id) | sparkrise.asset_artifact (artifact_id) | LR | N:1 |
| REL-231 | sparkrise.distribution_publish_task (script_revision_ref) | sparkrise.plan_script_revision (script_revision_id) | LR | N:1 |
| REL-232 | sparkrise.distribution_publish_receipt (tenant_id, publish_id) | sparkrise.distribution_publish_task (tenant_id, publish_id) | FK | 0..N:1 |
| REL-233 | sparkrise.distribution_publish_receipt (tenant_id, provider_account_ref) | sparkrise.distribution_platform_account (tenant_id, pa_id) | FK | N:1 |
| REL-234 | sparkrise.insight_sync_task (platform_account_ref) | sparkrise.distribution_platform_account (pa_id) | LR | N:1 |
| REL-235 | sparkrise.insight_metric_observation (platform_account_ref) | sparkrise.distribution_platform_account (pa_id) | LR | N:1 |
| REL-236 | sparkrise.insight_data_import (source_account_ref) | sparkrise.distribution_platform_account (pa_id) | LR | N:1 |
| REL-237 | sparkrise.insight_import_row_error (tenant_id, import_id) | sparkrise.insight_data_import (tenant_id, import_id) | FK | N:1 |
| REL-238 | sparkrise.insight_iteration_suggestion (tenant_id, report_id) | sparkrise.insight_report (tenant_id, report_id) | FK | N:1 |
| REL-239 | sparkrise.insight_iteration_suggestion (applied_plan_id) | sparkrise.plan_plan (plan_id) | LR | N:1 |
| REL-240 | sparkrise.insight_metric_observation (content_id) | sparkrise.plan_content_item (content_id) | LR | N:1 |
| REL-241 | sparkrise.viral_viral_version (tenant_id, library_id, viral_id) | sparkrise.viral_viral (tenant_id, library_id, viral_id) | FK | N:1 |
| REL-242 | sparkrise.viral_viral (tenant_id, viral_id, current_version_id) | sparkrise.viral_viral_version (tenant_id, viral_id, version_id) | FK | 0..1:1 |
| REL-243 | sparkrise.viral_viral_video (tenant_id, viral_id, version_id) | sparkrise.viral_viral_version (tenant_id, viral_id, version_id) | FK | N:1 |
| REL-244 | sparkrise.viral_viral_video (task_id) | sparkrise.production_generate_task (task_id) | LR | N:1 |
| REL-245 | sparkrise.viral_viral_video (production_run_ref) | 模块模板.workflow_run (run_id) | LR | N:1 |
| REL-246 | sparkrise.viral_viral (source_object_id) | sparkrise.asset_object_manifest (object_id) | LR | N:1 |
| REL-247 | sparkrise.ai_model_version (provider_account_ref) | sparkrise.ai_provider_account (provider_account_id) | FK | N:1 |
| REL-248 | sparkrise.ai_provider_call (model_version_id) | sparkrise.ai_model_version (model_version_id) | FK | N:1 |
| REL-249 | sparkrise.ai_provider_call (prompt_version_id) | sparkrise.ai_prompt_version (prompt_version_id) | FK | N:1 |
| REL-250 | sparkrise.ai_provider_call (provider_account_ref, provider_code) | sparkrise.ai_provider_account (provider_account_id, provider_code) | FK | N:1 |
| REL-251 | sparkrise.ai_provider_callback (tenant_id, call_id) | sparkrise.ai_provider_call (tenant_id, call_id) | FK | 0..N:1 |
| REL-252 | sparkrise.ai_provider_callback (provider_account_ref, provider_code) | sparkrise.ai_provider_account (provider_account_id, provider_code) | FK | N:1 |
| REL-253 | sparkrise.ai_budget_reservation (tenant_id, budget_account_id, currency) | sparkrise.ai_budget_account (tenant_id, budget_account_id, currency) | FK | N:1 |
| REL-254 | sparkrise.ai_budget_reservation (tenant_id, call_id, currency) | sparkrise.ai_provider_call (tenant_id, call_id, currency) | FK | 0..1:1 |
| REL-255 | sparkrise.ai_provider_call (budget_reservation_id) | sparkrise.ai_budget_reservation (budget_reservation_id) | LR | 1:1 |
| REL-256 | sparkrise.ai_provider_cost_entry (tenant_id, call_id, currency) | sparkrise.ai_provider_call (tenant_id, call_id, currency) | FK | N:1 |
| REL-257 | sparkrise.ai_provider_cost_entry (tenant_id, budget_account_id, currency) | sparkrise.ai_budget_account (tenant_id, budget_account_id, currency) | FK | N:1 |
| REL-258 | sparkrise.ai_provider_cost_entry (tenant_id, budget_reservation_id) | sparkrise.ai_budget_reservation (tenant_id, budget_reservation_id) | FK | N:1 |
| REL-259 | sparkrise.ai_provider_cost_entry (provider_account_ref) | sparkrise.ai_provider_account (provider_account_id) | FK | N:1 |
| REL-260 | sparkrise.ai_provider_cost_entry (tenant_id, provider_callback_ref) | sparkrise.ai_provider_callback (tenant_id, callback_id) | FK | N:1 |
| REL-261 | sparkrise.asset_stage_cache (model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-262 | sparkrise.asset_stage_cache (prompt_version_id) | sparkrise.ai_prompt_version (prompt_version_id) | LR | N:1 |
| REL-263 | sparkrise.asset_chunk (embedding_model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-264 | sparkrise.asset_artifact (model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-265 | sparkrise.plan_plan (model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-266 | sparkrise.plan_plan (prompt_version_id) | sparkrise.ai_prompt_version (prompt_version_id) | LR | N:1 |
| REL-267 | sparkrise.plan_plan (workflow_version_id) | sparkrise.ai_workflow_definition (workflow_version_id) | LR | N:1 |
| REL-268 | sparkrise.production_generate_task (model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-269 | sparkrise.production_generate_task (prompt_version_id) | sparkrise.ai_prompt_version (prompt_version_id) | LR | N:1 |
| REL-270 | sparkrise.production_generate_task (workflow_version_id) | sparkrise.ai_workflow_definition (workflow_version_id) | LR | N:1 |
| REL-271 | sparkrise.production_regen_shot (model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-272 | sparkrise.insight_report (model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-273 | sparkrise.insight_report (prompt_version_id) | sparkrise.ai_prompt_version (prompt_version_id) | LR | N:1 |
| REL-274 | sparkrise.insight_report (workflow_version_id) | sparkrise.ai_workflow_definition (workflow_version_id) | LR | N:1 |
| REL-275 | sparkrise.viral_viral_version (model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-276 | sparkrise.viral_viral_version (prompt_version_id) | sparkrise.ai_prompt_version (prompt_version_id) | LR | N:1 |
| REL-277 | sparkrise.viral_viral_version (workflow_version_id) | sparkrise.ai_workflow_definition (workflow_version_id) | LR | N:1 |
| REL-278 | 模块模板.workflow_run (workflow_version_id) | sparkrise.ai_workflow_definition (workflow_version_id) | LR | N:1 |
| REL-279 | 模块模板.workflow_step (model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-280 | sparkrise.asset_index_version (embedding_model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-281 | sparkrise.asset_model_access_policy (model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-282 | 模块模板.audit_record (model_version_id) | sparkrise.ai_model_version (model_version_id) | LR | N:1 |
| REL-283 | sparkrise.asset_parse_task (tenant_id, workflow_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-284 | sparkrise.asset_knowledge (tenant_id, workflow_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-285 | sparkrise.asset_export_file (tenant_id, workflow_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-286 | sparkrise.plan_plan (tenant_id, workflow_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-287 | sparkrise.production_generate_task (tenant_id, workflow_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-288 | sparkrise.production_edit_version (tenant_id, render_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-289 | sparkrise.production_regen_shot (tenant_id, workflow_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-290 | sparkrise.distribution_publish_task (tenant_id, workflow_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-291 | sparkrise.insight_data_import (tenant_id, workflow_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-292 | sparkrise.insight_sync_task (tenant_id, workflow_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-293 | sparkrise.insight_report (tenant_id, workflow_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-294 | sparkrise.viral_viral (tenant_id, workflow_run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-295 | 模块模板.workflow_step (tenant_id, run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-296 | 模块模板.workflow_attempt (tenant_id, run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-297 | 模块模板.workflow_event (tenant_id, run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-298 | 模块模板.workflow_approval (tenant_id, run_id) | 模块模板.workflow_run (tenant_id, run_id) | FK | N:1 |
| REL-299 | 模块模板.audit_record (tenant_id, workflow_run_ref) | 模块模板.workflow_run (tenant_id, run_id) | FK | 0..N:1 |
| REL-300 | sparkrise.production_generate_task (tenant_id, approval_ref) | 模块模板.workflow_approval (tenant_id, approval_id) | FK | 0..N:1 |
| REL-301 | sparkrise.asset_parse_task (tenant_id, asset_id, asset_version_id) | sparkrise.asset_asset_version (tenant_id, asset_id, version_id) | FK | N:1 |
| REL-302 | sparkrise.asset_model_access_policy (budget_policy_ref) | sparkrise.account_business_policy (policy_id) | LR | 0..N:1 |
| REL-303 | sparkrise.asset_hierarchy_schema (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-304 | sparkrise.asset_business_hierarchy (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-305 | sparkrise.asset_business_node (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-306 | sparkrise.asset_business_node_closure (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-307 | sparkrise.asset_hierarchy_change (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-308 | sparkrise.asset_company_profile (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-309 | sparkrise.asset_product_profile (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | FK | N:1 |
| REL-310 | sparkrise.asset_business_hierarchy (tenant_id, library_id, active_schema_id) | sparkrise.asset_hierarchy_schema (tenant_id, library_id, schema_id) | FK | 0..N:1 |
| REL-311 | sparkrise.asset_business_node (tenant_id, library_id, parent_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | 0..N:1 |
| REL-312 | sparkrise.asset_business_node_closure (tenant_id, library_id, ancestor_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-313 | sparkrise.asset_business_node_closure (tenant_id, library_id, descendant_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-314 | sparkrise.asset_hierarchy_change (tenant_id, library_id, before_schema_id) | sparkrise.asset_hierarchy_schema (tenant_id, library_id, schema_id) | FK | N:1 |
| REL-315 | sparkrise.asset_hierarchy_change (tenant_id, library_id, after_schema_id) | sparkrise.asset_hierarchy_schema (tenant_id, library_id, schema_id) | FK | N:1 |
| REL-316 | sparkrise.asset_hierarchy_change (tenant_id, library_id, target_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-317 | sparkrise.asset_hierarchy_change (tenant_id, library_id, inverse_of_change_id) | sparkrise.asset_hierarchy_change (tenant_id, library_id, change_id) | FK | 0..N:1 |
| REL-318 | sparkrise.asset_company_profile (tenant_id, library_id, node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-319 | sparkrise.asset_product_profile (tenant_id, library_id, node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-320 | sparkrise.asset_brand_profile (tenant_id, library_id, brand_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-321 | sparkrise.account_billing_record (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-322 | sparkrise.account_notification (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-323 | sparkrise.asset_category (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-324 | sparkrise.asset_asset (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-325 | sparkrise.asset_asset_version (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-326 | sparkrise.asset_parse_task (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-327 | sparkrise.asset_stage_cache (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-328 | sparkrise.asset_chunk (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-329 | sparkrise.asset_knowledge (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-330 | sparkrise.asset_avatar (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-331 | sparkrise.asset_artifact (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-332 | sparkrise.asset_custom_field_def (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-333 | sparkrise.asset_custom_field_value (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-334 | sparkrise.asset_migration_record (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-335 | sparkrise.asset_export_file (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-336 | sparkrise.asset_export_record (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-337 | sparkrise.plan_plan (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-338 | sparkrise.plan_content_item (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-339 | sparkrise.production_generate_task (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-340 | sparkrise.production_edit_version (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-341 | sparkrise.production_regen_shot (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-342 | sparkrise.asset_ai_label_record (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-343 | sparkrise.distribution_platform_account (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-344 | sparkrise.distribution_publish_task (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-345 | sparkrise.insight_data_import (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-346 | sparkrise.insight_sync_task (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-347 | sparkrise.insight_report (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-348 | sparkrise.insight_iteration_suggestion (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-349 | sparkrise.insight_event (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-350 | sparkrise.viral_viral (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-351 | sparkrise.viral_viral_version (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-352 | sparkrise.viral_viral_video (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-353 | sparkrise.plan_script_revision (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-354 | 模块模板.workflow_run (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | 0..N:1 |
| REL-355 | 模块模板.workflow_step (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | 0..N:1 |
| REL-356 | 模块模板.workflow_attempt (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | 0..N:1 |
| REL-357 | 模块模板.workflow_event (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | 0..N:1 |
| REL-358 | 模块模板.workflow_approval (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | 0..N:1 |
| REL-359 | 模块模板.outbox_event (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | 0..N:1 |
| REL-360 | sparkrise.asset_asset_reference (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-361 | sparkrise.asset_object_manifest (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | 0..N:1 |
| REL-362 | sparkrise.asset_index_version (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-363 | sparkrise.asset_index_sync_task (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | N:1 |
| REL-364 | sparkrise.asset_model_access_policy (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | FK | 0..N:1 |
| REL-365 | sparkrise.ai_provider_call (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | 0..N:1 |
| REL-366 | sparkrise.distribution_publish_receipt (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-367 | sparkrise.insight_metric_observation (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-368 | sparkrise.insight_import_row_error (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-369 | 模块模板.audit_record (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-370 | 模块模板.dead_letter (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | 0..N:1 |
| REL-371 | 模块模板.alert_record (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | 0..N:1 |
| REL-372 | sparkrise.account_platform_operator (linked_account_id) | sparkrise.account_account (account_id) | FK | 0..N:1 |
| REL-373 | sparkrise.account_admin_operation (requester_operator_id) | sparkrise.account_platform_operator (operator_id) | FK | N:1 |
| REL-374 | sparkrise.account_admin_operation (approver_operator_id) | sparkrise.account_platform_operator (operator_id) | FK | 0..N:1 |
| REL-375 | sparkrise.account_admin_operation (target_tenant_id) | sparkrise.account_tenant (tenant_id) | LR | 0..N:1 |
| REL-376 | sparkrise.account_customer_invitation (tenant_id) | sparkrise.account_tenant (tenant_id) | FK | N:1 |
| REL-377 | sparkrise.account_customer_invitation (invitee_account_id) | sparkrise.account_account (account_id) | FK | 0..N:1 |
| REL-378 | sparkrise.account_customer_invitation (created_by_account_id) | sparkrise.account_account (account_id) | FK | 0..N:1 |
| REL-379 | sparkrise.account_customer_invitation (accepted_account_id) | sparkrise.account_account (account_id) | FK | 0..N:1 |
| REL-380 | sparkrise.account_customer_invitation (created_by_operator_id) | sparkrise.account_platform_operator (operator_id) | FK | 0..N:1 |
| REL-381 | sparkrise.account_customer_invitation (tenant_id, accepted_membership_id) | sparkrise.account_membership (tenant_id, membership_id) | FK | 0..N:1 |
| REL-382 | sparkrise.account_billing_record (admin_operation_id) | sparkrise.account_admin_operation (operation_id) | FK | 0..N:1 |
| REL-383 | sparkrise.account_billing_record (actor_operator_id) | sparkrise.account_platform_operator (operator_id) | FK | 0..N:1 |
| REL-384 | 模块模板.configuration_version (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | 0..N:1 |
| REL-385 | 模块模板.configuration_version (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | 0..N:1 |
| REL-386 | 模块模板.configuration_version (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | 0..N:1 |
| REL-387 | 模块模板.configuration_version (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | 0..N:1 |
| REL-388 | 模块模板.configuration_version (source_operation_id) | sparkrise.account_admin_operation (operation_id) | LR | 0..N:1 |
| REL-389 | 模块模板.configuration_binding (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | 0..N:1 |
| REL-390 | 模块模板.configuration_binding (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | 0..N:1 |
| REL-391 | 模块模板.configuration_binding (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | 0..N:1 |
| REL-392 | 模块模板.configuration_binding (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | 0..N:1 |
| REL-393 | 模块模板.configuration_binding (source_operation_id) | sparkrise.account_admin_operation (operation_id) | LR | 0..N:1 |
| REL-394 | 模块模板.configuration_binding (owner_code, config_key, scope_key, active_version_id) | 模块模板.configuration_version (owner_code, config_key, scope_key, config_version_id) | FK | 0..N:1 |
| REL-414 | sparkrise.conversation_conversation (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-415 | sparkrise.conversation_conversation (owner_account_id) | sparkrise.account_account (account_id) | LR | N:1 |
| REL-395 | sparkrise.conversation_conversation (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-396 | sparkrise.conversation_conversation (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-397 | sparkrise.conversation_conversation (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-398 | sparkrise.conversation_conversation_turn (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-399 | sparkrise.conversation_conversation_turn (owner_account_id) | sparkrise.account_account (account_id) | LR | N:1 |
| REL-400 | sparkrise.conversation_conversation_turn (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-401 | sparkrise.conversation_conversation_turn (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-402 | sparkrise.conversation_conversation_turn (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-403 | sparkrise.conversation_conversation_message (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-404 | sparkrise.conversation_conversation_message (owner_account_id) | sparkrise.account_account (account_id) | LR | N:1 |
| REL-405 | sparkrise.conversation_conversation_message (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-406 | sparkrise.conversation_conversation_message (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-407 | sparkrise.conversation_conversation_message (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-408 | sparkrise.conversation_conversation_turn (tenant_id, owner_account_id, conversation_id) | sparkrise.conversation_conversation (tenant_id, owner_account_id, conversation_id) | FK | N:1 |
| REL-409 | sparkrise.conversation_conversation_message (tenant_id, owner_account_id, conversation_id) | sparkrise.conversation_conversation (tenant_id, owner_account_id, conversation_id) | FK | N:1 |
| REL-410 | sparkrise.conversation_conversation_message (tenant_id, owner_account_id, conversation_id, turn_id) | sparkrise.conversation_conversation_turn (tenant_id, owner_account_id, conversation_id, turn_id) | FK | N:1 |
| REL-411 | 模块模板.workflow_run (private_account_id) | sparkrise.account_account (account_id) | LR | N:1 |
| REL-412 | sparkrise.ai_provider_call (private_account_id) | sparkrise.account_account (account_id) | LR | N:1 |
| REL-413 | sparkrise.conversation_conversation_turn (tenant_id, owner_account_id, conversation_id, run_id) | 模块模板.workflow_run (tenant_id, private_account_id, conversation_id, run_id) | FK | N:1 |
| REL-416 | sparkrise.account_recharge_order (tenant_id) | sparkrise.account_tenant (tenant_id) | FK | N:1（可空指针为0..N:1） |
| REL-417 | sparkrise.account_recharge_order (tenant_id, points_account_id) | sparkrise.account_points_account (tenant_id, points_account_id) | FK | N:1（可空指针为0..N:1） |
| REL-418 | sparkrise.account_recharge_order (buyer_account_id) | sparkrise.account_account (account_id) | FK | N:1（可空指针为0..N:1） |
| REL-419 | sparkrise.account_recharge_order (pricing_policy_id) | sparkrise.account_business_policy (policy_id) | FK | N:1（可空指针为0..N:1） |
| REL-420 | sparkrise.account_recharge_order (tenant_id, receipt_entry_id) | sparkrise.account_cash_entry (tenant_id, entry_id) | FK | N:1（可空指针为0..N:1） |
| REL-421 | sparkrise.account_recharge_order (tenant_id, refund_source_entry_id) | sparkrise.account_cash_entry (tenant_id, entry_id) | FK | N:1（可空指针为0..N:1） |
| REL-422 | sparkrise.account_recharge_order (tenant_id, refund_entry_id) | sparkrise.account_cash_entry (tenant_id, entry_id) | FK | N:1（可空指针为0..N:1） |
| REL-423 | sparkrise.account_recharge_order (tenant_id, refund_reservation_id) | sparkrise.account_points_reservation (tenant_id, reservation_id) | FK | N:1（可空指针为0..N:1） |
| REL-424 | sparkrise.account_recharge_order (refund_operation_id) | sparkrise.account_admin_operation (operation_id) | FK | N:1（可空指针为0..N:1） |
| REL-425 | sparkrise.account_cash_entry (tenant_id, order_id) | sparkrise.account_recharge_order (tenant_id, order_id) | FK | N:1（可空指针为0..N:1） |
| REL-426 | sparkrise.account_cash_entry (admin_operation_id) | sparkrise.account_admin_operation (operation_id) | FK | N:1（可空指针为0..N:1） |
| REL-427 | sparkrise.account_cash_entry (actor_operator_id) | sparkrise.account_platform_operator (operator_id) | FK | N:1（可空指针为0..N:1） |
| REL-428 | sparkrise.account_cash_entry (approver_operator_id) | sparkrise.account_platform_operator (operator_id) | FK | N:1（可空指针为0..N:1） |
| REL-429 | sparkrise.account_cash_entry (tenant_id, origin_entry_id) | sparkrise.account_cash_entry (tenant_id, entry_id) | FK | N:1（可空指针为0..N:1） |
| REL-430 | sparkrise.account_cash_entry (tenant_id, billing_record_id) | sparkrise.account_billing_record (tenant_id, bill_id) | FK | N:1（可空指针为0..N:1） |
| REL-431 | sparkrise.distribution_credential_version (tenant_id, pa_id) | sparkrise.distribution_platform_account (tenant_id, pa_id) | FK | N:1 |
| REL-432 | sparkrise.distribution_credential_version (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-433 | sparkrise.viral_viral (source_evidence_ref) | sparkrise.insight_market_evidence (evidence_id) | LR | N:1 |
| REL-434 | sparkrise.insight_market_query (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-435 | sparkrise.insight_market_query (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-436 | sparkrise.insight_market_query (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-437 | sparkrise.insight_market_query (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-438 | sparkrise.insight_market_query (actor_account_id) | sparkrise.account_account (account_id) | LR | N:1 |
| REL-439 | sparkrise.insight_market_query (tenant_id, budget_ref) | sparkrise.insight_market_budget (tenant_id, budget_id) | FK | N:1（可空指针为0..N:1） |
| REL-440 | sparkrise.insight_market_call (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-441 | sparkrise.insight_market_call (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-442 | sparkrise.insight_market_call (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-443 | sparkrise.insight_market_call (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-444 | sparkrise.insight_market_call (tenant_id, query_id) | sparkrise.insight_market_query (tenant_id, query_id) | FK | N:1 |
| REL-445 | sparkrise.insight_market_evidence (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |
| REL-446 | sparkrise.insight_market_evidence (tenant_id, workspace_id) | sparkrise.account_workspace (tenant_id, workspace_id) | LR | N:1 |
| REL-447 | sparkrise.insight_market_evidence (tenant_id, library_id) | sparkrise.asset_library (tenant_id, library_id) | LR | N:1 |
| REL-448 | sparkrise.insight_market_evidence (tenant_id, library_id, business_node_id) | sparkrise.asset_business_node (tenant_id, library_id, node_id) | LR | N:1 |
| REL-449 | sparkrise.insight_market_evidence (tenant_id, query_id) | sparkrise.insight_market_query (tenant_id, query_id) | FK | N:1 |
| REL-450 | sparkrise.insight_market_evidence (tenant_id, call_id) | sparkrise.insight_market_call (tenant_id, call_id) | FK | N:1 |
| REL-451 | sparkrise.insight_market_budget (tenant_id) | sparkrise.account_tenant (tenant_id) | LR | N:1 |

## 6. 生命周期、事务与恢复

身份当前授权→素材许可/节点范围→固定脚本/素材版本→本模块run/Outbox→模型原call或受限Job→登记产物→点数/供应商费用对账→发布回执/指标，是主要数据流。本文连线只描述引用，不允许跨模块大事务。

- 单模块短事务内维护聚合、步骤、事件与回执；跨模块先结束源UoW再调port/提交目标，本地Inbox和目标变化同事务。
- 外部模型/平台/对象存储不是SQL事务一部分；先有持久意图再外呼，重复投递核原command/hash/lease，未知结果保持unknown并查原，不能当失败后重付费。
- 资产当前版本/脚本确认指针等先建主记录再版本再指针，允许初始化NULL不等于ready时可缺失。
- 数据删除不级联清账本/费用/历史，先撤当前读/许可并记墓碑；GC按引用、保留和任务水位。私聊正文只在本人conversation范围，不以同租户管理员开放读取。
- 恢复先权限/墓碑/账本/原调用/凭据密文可解密，再索引/任务/开放；新事实产生后不能恢复旧库抹掉新账单。备份及恢复见[受控备份说明](../deploy/backup/README.md)。

## 7. 核验范围

本次验证的是仓库冻结SQL与设计关系的静态一致性，不证明云端已建表、授权最小化、迁移通过或运行时逻辑已正确。字段/候选键/并发/SQL执行计划/恢复仍需隔离MySQL实测。
