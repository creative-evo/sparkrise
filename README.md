# SparkRise

当前目标：[21 V6.1完整技术方案](deliverables/21-前端后端AI与部署完整技术方案.md)，WL-097/2026-12-10。九业务模块的模块化单体；Vue客户/管理两端，Python/FastAPI一个web，一control＋六Celery worker，Celery Redis Broker。MySQL单sparkrise库/模块前缀，Nacos仅非敏感运行配置及SecretRef，首期Secret最小只读挂载/未来密钥服务adapter，动态OAuthToken加密版本存储。

8常驻应用服务/18应用DB池上限，13固定Celery队列/SQL死信；94表定义1790字段186规划位置430关系定义不是已建表统计。公开175方法/138族、客户27管理13路由、31CFG/49UE/106追踪保留。原七阶段/真实模型/Qdrant混合检索/HyperFrames＋可信GSAP/FFmpeg、原六/ai、可配置业务树/独立后台/本人私聊继续；本批方案已切Celery，未引入DBOS；代码/实际部署未切换。

- 施工治理：[AGENTS](AGENTS.md)、[裁决00](deliverables/00-主理人裁决单.md)、[实施04](deliverables/04-功能单元任务卡.md)、[总手册30](deliverables/30-从0到1开发交付总手册.md)。
- 模块与运行：[24](deliverables/24-后端模块化单体与AI模块详细设计.md)；API/DTO：[03](deliverables/03-技术方案.md)/[31](deliverables/31-接口DTO与内部事件实施合同.md)；AI：[32](deliverables/32-AI工作流结构化输出与评测规范.md)。
- 事务/字典：[25](deliverables/25-目标数据库表结构与迁移设计.md)/[26](deliverables/26-完整目标数据库设计说明.md)；查询：[36](deliverables/36-模块查询执行与一致性规范.md)；规范：[37](deliverables/37-开发规范与安全工程准则.md)。
- 前端/身份/后台/私聊：deliverables/23、27、28、29；需求01/产品02和原始docs/materials只读证据。
- 部署/Secret/Nacos：[部署方案](docs/DEPLOYMENT-GUIDE.md)§12；[备份](deploy/backup/README.md)；[开通验收33](deliverables/33-外部依赖开通与上线验收资料清单.md)。
- 审核：[34](deliverables/34-原始需求与当前设计一致性审核.md)/[35](deliverables/35-项目文档整体架构与逻辑审核报告.md)；[变更22](deliverables/22-文档修改清单列表.md)§47；状态08/38/日志07/39。

代码/配置/DDL/真实部署需具体计划明确批准。deploy实物与archive历史不等于当前方案实现，旧24/36文件名已重命名，旧微服务/生产KMS必选条款退役。40保历史评估，41保未采纳框架比较，均不能覆盖21；技术只维护Markdown，原DOCX归档ZIP保持取证。

开发完成须按[37号规范](deliverables/37-开发规范与安全工程准则.md)§16完成自测/单元/集成与报告，Celery专项§17、测试规范验收§18；全部真实结果按not_run/blocked登记，不能以文档通过代运行。

[42号缺口复核](deliverables/42-开发缺口核查报告.md)现为V3.0/WL099：13项逐源纠错并修真实细化，原服务器全空/零风险删除无可追溯证据不采纳；只文档，实际制品仍待批准实施。最新记录22§49，所属技术源保持21 V6.1/24 runtime.v6，不能按旧报告重建平行架构。

[44号施工核查](deliverables/44-开发缺口核查报告V4.md)已修V4.1，真实设计/计划差距已补，实际制品仍未实施；[43号](deliverables/43-S0批次实施计划与批准单.md)V2.0集中四个独立待审工作包，不是已批准执行。Redis/卷/资源/维护和PITR/权限只所属源，最新修改22§50，框架/接口/字段/原业务范围保持。

[46号网关层评估](deliverables/46-网关层职责与架构选型评估.md)：保留Nginx入口职责和同web应用鉴权，首期不新增独立API网关。21/37旧术语已纠正，真实Nginx配置未适配，不能按旧双upstream施工；最新修改22§51，专题工程验收均not_run。

58-A当前交付：见[分阶段批准与状态](deliverables/58-生产整改补复制与部署分阶段实施批准计划.md)和[本地整改验证](deliverables/workplans/production-remediation/verification.md)。本轮仅本地制品修正、自测和正式目录补复制；未SSH、未生产部署。Secret/Nacos启动装配、真实第三方AI闭环、监控/完整灾备及真实隔离验收仍为后续门禁，不能用上述历史“待实施”或本轮静态通过推断整个系统已可上线。
