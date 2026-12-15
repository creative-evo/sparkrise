# 字段、JSON与历史数据解释约定

日期：2026-12-15。返回[数据库入口](README.md)；逐表见dictionary各模块，关系见[关系清单](RELATIONSHIPS.md)。

本页从设计字段源完整保留统一字段规则、JS-01～JS-22与最新存储解释补充，作为SQL注释中JS编号的查阅入口。设计中提及的合同/日志编号是追溯标识，不是本目录缺失文件的下载链接；本页不替代API精确DTO或宣称所有规则已经实现。

**读法**：字段类型/NULL/默认/生成表达式/索引以冻结SQL及逐表字典为准。以下设计规则属于应用应满足的约束；当前DDL没有CHECK，不把设计规则直接当数据库强制。普通文本表默认排序规则实际为utf8mb4_0900_ai_ci，ASCII标识等列按自身定义覆盖；下文设计关于归一/二进制比较的要求仍须由具体列/应用核对，不能凭文字推断SQL已按此实现。

## 2. 统一字段与关系规则

### 2.1 类型、时间、默认值和注释

- 所有字段表均已展开公共列；不要求读者自行补tenant_id/时间/revision。ID统一为VARCHAR(150) CHARACTER SET ascii COLLATE ascii_bin，由服务生成稳定不透明标识，不用名称或“全局第一条”兜底。
- 普通业务文本默认utf8mb4与二进制比较排序规则；索引按真实字节/长度验证。登录名与业务唯一名称使用NFKC、去首尾空白和Unicode casefold归一，显示值原样保留；active_name存归一结果，不悄悄更换全库排序规则。归一结果超字段长度时拒绝，不截断。
- DATETIME(6)统一UTC、应用显式写入；DATE代表业务日历日期；TIME结合timezone解释。导入本地时间需明确来源时区后转换，不能简单把新旧时间混存。
- 金额DECIMAL(18,6)+currency，点数BIGINT；金额不使用FLOAT/DOUBLE。供应商最小计费单位、币种小数和舍入政策必须验证，原始计价小数以字符串保留在证据快照，不能因存储精度不足记成免费。
- JSON不设通用空对象DB默认，调用方按明确schema写入。NULL表示确实不适用/尚未关联，不能用空字符串、'*'库ID或伪造tenant代替。注释栏是后续SQL COMMENT的语义文本。
- 所有表有created_at/updated_at/revision；不可变账单/事件/费用/回执的载荷不更新，处理状态或受控确认字段按表规则改变。revision是行条件更新版本；业务历史version_no另有含义。

### 2.2 键、范围与级联

PK=主键；UK=唯一键；IX=普通索引；FK=同域物理外键；LR=逻辑引用。FK的tenant/库组合必须齐全、两侧类型和字符集一致，并声明父候选唯一键。所有物理外键默认ON DELETE/UPDATE RESTRICT；**不使用复合键SET NULL把tenant_id一起清空，不级联删除账本/历史**。可选子ID清空由领域命令条件更新完成。

技术消息/告警的scope_kind允许tenant/platform，scope_key非空并与tenant_id对应；platform只能由受控服务产生。目录catalog_scope允许global/tenant，scope_key=platform或tenant:<id>，global的owner_tenant_id为NULL；可空字段参与UNIQUE时必须逐表说明归一键或生成列。

FK只证明存在/范围，不能代替能力/许可/目录可见性校验。跨域LR必须定义拥有服务、对象类型、ID/版本和输入hash，通过授权API、不可变快照与事件对账维护；不得建立跨模块外键或给服务通用超级账号。

### 2.3 循环、未知和版本

素材→当前版本、条目→确认脚本等指针先允许NULL，先插主记录、插版本、再更新指针，同域事务提交前检查完整性。ProviderCall→预算预约反指针不建立反向即时FK；预算预约→调用是物理FK，二者在同一UoW内创建，提交后才可外呼。

已验证但未匹配任务的回调可留orphaned，不能猜tenant或重发。领域查询投影只有一个拥有服务更新，带last_run_version/revision；查询投影不是第二个状态机。历史输入/模型/素材/许可/脚本版本不因当前资源修改或删除清空。


## 6. JSON、对象引用与状态合同

### 6.1 JSON契约目录

| 合同 | 适用列 | 必要结构/含义 | 校验与权威边界 |
| --- | --- | --- | --- |
| JS-01 字符串/ID集合 | tone_tags/tags/auth_channels/channels/platforms/project_tags/knowledge_ids/asset_refs | array；project_tags是category_id，其他ID列表需授权/版本快照，文本标签不当作ID | 元素去重/长度/白名单；禁止把project_tags写进tags；ID列表只是查询输入摘要 |
| JS-02 品牌样式 | brand_colors/logo_rules | 颜色字符串数组；Logo对象含受控位置/留白/适用场景规则 | 不接受脚本/CSS注入/任意URL；实际可访问性另测 |
| JS-03 媒体与角度 | angles_3d | schema_version及angles数组，每项angle_id、角度、object_id/稳定key、序号 | 只关联私有已验证对象；不是用户输入可执行3D/HTML |
| JS-04 数字人/权利 | params/license_snapshot/rights_declaration | params_schema_version、受控形象/音色参数；权利含rights_holder/channels/valid_from/valid_until/evidence_object_id/status/version | 用户声明不等于有效授权；固定快照hash，证据私有鉴权 |
| JS-05 脚本分镜 | storyboard/script_snapshot/source_snapshot | plan.storyboard使用script-storage.v1={schema_version,metadata,shots}；metadata与严格ScriptV1重组见32§7.2/31§26；resource_ref含service/type/id/revision/hash | 模型输出不可信，schema+授权+时长规则校验；不可执行工具指令 |
| JS-06 时间轴 | tracks/subtitles/replaced_clips/style_params | schema_version、tracks/clips[{clip_id,source_ref,start_sec,duration_sec,trim_in,trim_out}]；字幕含start/end/text | 坐标边界/重叠规则明确，只有tracks是轨道真值，其他为同revision快照，不接受任意HTML渲染 |
| JS-07 目录/模板 | capabilities/adapter_config/input_schema/pricing/region_policy | 模态、长度/分辨率/并发限制；适配器白名单参数；价格unit/currency/decimal字符串/version/地域 | Secret单独引用；不把模型名当实际能力；每次调用固定版本 |
| JS-08 费用用量 | usage/usage_snapshot/pricing_snapshot | provider/model、input/output token/字符/秒/张等白名单单位；原始精确十进制字符串、费率版本、确认事件来源 | 不能混单位/币种；未知不记0；入账精度/舍入按供应商验收 |
| JS-09 指标 | counts/public_metrics/caliber_snapshot/data_snapshot | counts白名单见6.2；caliber含snapshot或increment、窗口、时区、来源、币种和聚合方式 | 模型不能编造计数；快照不重复求和；报告固定原证据 |
| JS-10 自定义字段 | validation_schema/definition_snapshot/field_value/custom_fields | DBT025已有definition_snapshot列按custom-field-definition.v1固定ID/语义版本/名称/类型/required/schema，field_value仅typed值；跨模块/plan.custom_fields按custom-field-value.v1组合冻结投影，见31§28 | 保留历史定义快照，禁止求值任意表达式；旧自由文本导入先按类型编码而非盲parse |
| JS-11 消息与阶段结果 | payload/output_json/input_snapshot/provider_ref/result_mapping/result_snapshot/structure_json/hooks | event/run/workflow/schema版本指定具体注册schema；input/output引用受控对象或不可变版本 | 不存在“任何JSON都算合法”的兜底；消息有source/event_id/hash，模型输出按工作流schema白名单 |
| JS-12 审核/告警/隐私 | violations/evidence/detail/safe_metadata/feature_json | rule_id、target_revision、decision、脱敏摘要、证据hash/ref；trace/event关联 | 不存口令、完整token、签名URL或客户完整敏感原文；hash也不是匿名化保证 |
| JS-13 业务输入 | content_style/scenes/selling_points/priority_products/brand_constraints/input_snapshot | 自由文本仍用LONGTEXT；结构化数组/对象按业务表字段类型，不强行把原文字段转JSON | 长度/权限/引用校验；品牌约束和实际输入使用时冻结 |
| JS-14 业务策略 | business_policy.policy_body | schema_version及policy_key判别：pricing含pure_ai_points=10/mix_cut_points=12/动作规则；model_budget含currency/window_seconds/max_cost/max_tokens/max_concurrency | 点数与费用分开；预算策略只收紧全局/父run上限；新版本不改旧预约/账单 |
| JS-15 索引配置 | index_version.index_config | schema_version、dense/sparse命名与模型维度、BM25/分词器版本、RRF k=60和权重、payload过滤索引 | 与真实集合校验；切配置新建版本；权限过滤不由模型决定 |

每个实际JSON列在对应表注释与上表选择其注册合同；未有已审schema的列不得接纳任意模型/客户端对象。数组容量、媒体长度等运行上限由受控配置确定并在接口合同公开，不填未经样本验证的虚假容量承诺。

| JS-16 业务层级配置/变更 | hierarchy_schema.definition / business_node.attributes / hierarchy_change.change_body | definition含schema_version、types[type_code,label,profile_kind,attribute_schema,ui_schema]、allowed_edges、required_ancestor_roles、context_resolution；change含before/after/hash/影响集/版本 | 仅允许支持的字段/控件/操作符；无脚本、远程引用或任意正则；封版不可改，激活前全树预检 |
| JS-17 业务范围快照 | scope_snapshot及各域input_snapshot中的business_context | scope_kind、tenant/workspace/library、business_node_id、ancestor_path[{node_id,type_code,display_name,revision}]、resolved_profiles[{kind,node_id,profile_revision,hash}]、schema_id/hash、tree_revision、authz_revision | 固定历史输入；快照不是授权；使用前以当前路径和权利复核，不将移动后祖先偷偷替换进原任务 |
| JS-18 功能权益 | business_policy(policy_key=feature_access).policy_body / run input_snapshot.access_policy | schema_version/features[{feature_key,enabled,valid_from,valid_until,limits}]及接受时策略ID/版本/hash | feature/action/配额单位为代码白名单；缺策略拒绝新付费动作；不替代角色/对象授权/点数/许可 |
| JS-19 邀请/平台操作 | customer_invitation.scope_grants、platform_operator.role_codes、admin_operation.request_body/authentication_context/result_summary | 固定客户角色/节点grant与平台岗位动作目录；操作参数hash、双方认证/版本及最小结果 | token/口令/Key不入JSON；不能通过配置关闭MFA/双人/审计；幂等命令和真实回执 |
| JS-20 受控配置文档 | configuration_version.document / 目录schema描述 / 预览影响摘要 | 代码注册key/owner/schema_version/allowed_scopes/字段与硬界/合成规则/生效方式；document按已支持schema验证 | 无任意key/脚本/SQL/远程ref/Secret/客户原文；只配置已经实现的能力 |
| JS-21 配置使用证据 | run input_snapshot.configuration_refs / notification.configuration_refs | JS-21固定判别结构：[{owner_code,config_key,scope_key,resource_type,resource_id,revision,document_hash,binding_revision}]及effective_hash；resource_type由注册owner适配器白名单决定，generic_config的resource_id=config_version_id，专属资源为其主键；binding_revision仅generic分支非空 | 旧run和已发消息不随新配置改写；多owner为版本向量，不假称跨域原子快照 |
| JS-22 私有对话上下文与引文 | conversation_turn.context_message_ids / conversation_message.citations | schema_version；message_ids:[{message_id,seq,content_hash}]；citations:[{resource_type,resource_id,version_id,locator}]，数组有界，同一owner/会话前缀 | 服务端构造；授权资源先过滤并逐个回源；禁跨用户/跨会话history、永久签名URL或系统/工具原文 |

### 6.2 counts与派生指标

| 字段 | 类型/单位 | 注释 |
| --- | --- | --- |
| plays | BIGINT非负，次 | 播放次数 |
| likes | BIGINT非负，次 | 点赞次数 |
| comments | BIGINT非负，条 | 评论数 |
| shares | BIGINT非负，次 | 分享数 |
| completions | BIGINT非负，次 | 完播次数；完播率需说明分母 |
| favorites | BIGINT非负，次 | 收藏数 |
| followers_gain | BIGINT非负，人 | 本口径新增粉丝；若要净增含负值需单独口径，不能静默截0 |
| impressions | BIGINT非负，次 | 曝光次数 |
| clicks | BIGINT非负，次 | 点击次数 |
| conversions | BIGINT非负，次 | 转化次数 |
| CTR | 派生比率 | clicks/impressions，分母0为NULL；展示百分数不存100倍混用 |
| CPA | 派生金额 | spend/conversions，币种一致，分母0为NULL |
| ROI | 派生比率 | 本版定义(revenue-spend)/spend；与ROAS=revenue/spend区分，口径版本固定，分母0为NULL |

### 6.3 状态与接口呈现

workflow_run共12态，使用created/awaiting_reservation/queued/running/waiting_approval/retrying/finalizing/succeeded/failed/cancel_requested/cancelled/unknown，具体允许值在字段行列出。供应商调用、审核、索引、发布回执各有自己的状态，不能将名称相同当成同一状态机。用户界面从授权的领域查询模型呈现，不让客户端写成功/扣点/审核通过。

created→预约成功→queued→running→finalizing→succeeded是生成主链；unknown是副作用未知需对账，cancel_requested只表示已申请，真正停止/费用处理后才能cancelled。审批过期/输入变更不自动批准；最终成功之前必须确认资产登记与点数结算结果。

### 6.4 多态/数组引用

asset_reference、membership_scope、custom_field_value、audit_record.target、security_audit.target、export_file.biz和指标source_batch都携带类型或静态拥有域。消费run的source_snapshot对每项写owner_service/resource_type/id/revision/hash，服务端授权后生成；不能仅凭一个字符串ID任意跨域读表。

目录global资源可被授权tenant选用；FK存在不等于有权限。平台级Outbox/死信/告警只允许服务身份，不能把tenant=NULL解释为客户端管理员通行证。


## 13. CHG-007：精确合同到既有结构的投影（2026-12-14）

本轮DBT024/025/037/039/069结构不变，94定义/1790字段/186规划位置/430关系口径不变；只补字段使用规则及JS05/JS10受控格式。definition_snapshot是DBT025已有物理列，不是本轮新加。DBT024稳定field_id可变头，历史值/输入快照不可被更新头覆盖；版本与CAS见31§28。

DBT039.script仍LONGTEXT；storyboard为script-storage.v1，metadata精确含language/target_platform/ratio/target_duration_sec/voice_ref?/bgm_ref?/source_refs/brand_rule_refs，shots为32 ScriptV1镜头数组；title/cover_suggestion/bgm_suggestion按32§7.2组合完整脚本，必须从冻结存储复原，禁止取当前plan/default猜补。copy分支源证据仅内部，不能公共DTO泄露源私聊ID；无新script_snapshot列或假step。

DBT069.response_ref在private_copy_authorize仅31§26列出的安全授权metadata，可按authorization_revision受控重新当前授权，不存raw token/选区正文；目标业务成功回执不可据源成功伪造。AC21/CH02等继续查各已有资源/墓碑，不增account_workflow_run或删除假run表。新读写格式启用、旧数据映射与回退需独立实施计划，实际DDL/数据未动。
