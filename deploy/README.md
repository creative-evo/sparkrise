# deploy部署制品入口与验收边界

> 当前执行状态见文末“58-A本地整改现状”：仅本地整改，不是生产可用声明；旧命令须按当前门禁审核。

2026-12-14，按56 D02修订。**本文导航当前目标和上线门禁，不证明目录中某制品或服务器已按最新合同验收。** 本轮只改Markdown，没有执行Compose/脚本/DDL/SSH。旧README的WL-114运行/恢复主张原字节已[归档](../archive/process-docs/doc56-conflicts-before-20261214.tar.gz)，不删除历史，也不把其小样本演练升级为当前完整验收。

## 1. 权威入口

| 内容 | 唯一 owning source |
| --- | --- |
| 总架构 | [21-前端后端AI与部署完整技术方案](../deliverables/21-前端后端AI与部署完整技术方案.md) |
| 运行与队列 | [24-后端模块化单体与AI模块详细设计](../deliverables/24-后端模块化单体与AI模块详细设计.md) §15/16 |
| 事务/迁移/精确表列权限 | [25-目标数据库表结构与迁移设计](../deliverables/25-目标数据库表结构与迁移设计.md) §23/25；字段以[26](../deliverables/26-完整目标数据库设计说明.md)为准 |
| 部署/Secret/Nacos/指标/CDN | [DEPLOYMENT-GUIDE](../docs/DEPLOYMENT-GUIDE.md) §12/13/16/18 |
| 备份与PITR | [backup/README](backup/README.md) §6 |
| 环境资料与真实门禁 | [33-外部依赖开通与上线验收资料清单](../deliverables/33-外部依赖开通与上线验收资料清单.md)、[43-S0批次实施计划与批准单](../deliverables/43-S0批次实施计划与批准单.md) |
| 最新审核与实施边界 | [55](../deliverables/55-当前技术文档与前后端代码审核报告.md)、[56](../deliverables/56-当前技术文档逻辑复核报告.md)及[47](../deliverables/47-项目变更记录.md)；状态台账[08](../deliverables/08-未完成工作与遗留问题台账.md) |

所有入口使用精确文件名。旧24只有退役跳转，历史报告和包中的配置不参与当前构建或施工。

## 2. 当前目标名册

| 项 | 目标/计数边界 |
| --- | --- |
| 后端 | 九模块模块化单体，同一版本化应用制品 |
| 应用运行 | 1 web＋1 control＋6独立Celery prefork worker；8应用服务/14业务OS进程/6执行槽 |
| 应用DB池 | web4/control2/六执行子各2=18，父0、overflow0；运维/Nacos/备份/迁移另计 |
| 数据 | 单sparkrise业务库、九模块表前缀；Nacos官方独立库不当业务域删除 |
| 传输 | Celery Redis Broker，13固定队列、共同受审前缀；原SQL意图/租约/call/账本权威 |
| Redis | cache/work两实例，均noeviction；cache不驱逐安全状态，work AOF只是运输恢复辅助 |
| 配置与密钥 | Nacos只非敏感整版运行配置/SecretRef；静态值和Key在仓库/镜像外按workload只读挂载；动态Token仅distribution成熟AEAD密文版本 |
| 入口 | Nginx代理同一个web、客户/console固定双realm；生产web与重任务分机；K8s后置 |

**运行身份只有8个**：sr_web、sr_control、sr_w_ic、sr_w_ip、sr_w_bc、sr_w_bp、sr_w_media、sr_w_integration，分别绑定对应workload，具体名称/Host/精确表列/允许动作由25§25受审DbPermissionManifest校验。迁移、业务备份、全实例恢复、binlog归档、Nacos、审计等是独立运维用途，不能混算为“11运行身份”或18池。历史sr_audit不自动获得全库reader；有必要时只注册安全port/批准列权限。真实账号是否存在/权限是否正确必须另行盘点，不因本表执行建号或GRANT。

## 3. 文件责任与上线前检查

| 制品 | 当前责任 | 必须取得的证据 |
| --- | --- | --- |
| compose.infra.yml | MySQL/Nginx/Nacos/Qdrant/对象等基础设施 | 冻结配置/镜像hash、实际拓扑与网络/Secret/容量；不重复启动整套infra预建Redis |
| compose.redis-target.yml | 独立受审project内cache/work及新卷 | 两noeviction、ACL/TLS/真实cgroup/AOF/满内存、旧卷隔离/单writer，详部署§16 |
| compose.app.yml及镜像入口 | 同版本web/control/六worker与两静态前端构建 | 8/14/18/13、健康/签署配置/父子资源/网络与分机；不把静态容器算第九应用服务 |
| init/mysql与权限工具 | 批准范围内schema/初始化/精确授权 | 真实迁移head、可恢复备份、最小身份/表列清单；现有库不靠重启重跑initdb |
| nginx及web-nginx片段 | 双realm/History/SSE/私网metrics | 实际nginx检查＋真实HTTPS/Host/Origin/CSRF/SSE/伪代理头/Range/日志反例 |
| backup/backup.sh、restore.sh、archive-binlog.sh | 必须符合backup README的业务包/完整PITR包合同 | 文件存在/版本/范围/退出码/manifest/hash/连续binlog和隔离恢复；脚本名存在不等实现或验收 |

Compose project名/容器名/挂载路径/Host/端口必须随受审环境manifest冻结，不能从本README猜默认目录名、把单机DNS当跨机服务发现，或不核现存卷就整目录up。新增/修改制品先具体计划获批，运行变更另记47；本轮不给无环境范围的up/reload/恢复命令。

## 4. 不可延后的安全门禁

- 生产Secret值不放.env、Nacos、Git、镜像、命令行或普通日志；.gitignore不是加密/权限控制。.env如用于本地隔离测试只代表开发兼容状态，不构成生产例外。部署运行的bootstrap只含受审非敏感值/ref，Secret/Key用途与只读UID/ACL/轮换/恢复必须实测。文件只读不防宿主root。
- /internal/metrics仅监控网、telemetry-reader mTLS及专用代理用途凭据，Nginx与web双验；客户/console入口拒绝。不能以“以后加mTLS”通过生产门禁；具体TLS终止见部署§13补充及31§17。
- Nginx覆盖并剔除外来代理身份头；客户路径不在console开放，web私网端口不让客户绕过入口。CDN固定鉴权/源站和当前许可另验。
- Celery运输不带正文/Key，SQL恢复/unknown核费有界，不把ACK、队列为空、healthy或小样本测试当业务成功。
- 查询不得创建业务实体/隐式初始化；初始化只显式受审用例。媒体/HTML只固定无网无Secret Job，不把容器/浏览器沙箱当可延后选项。

## 5. 备份、恢复、保留与回退

当前完整合同只见[backup/README](backup/README.md) §6：业务包一次一致快照覆盖全部已激活模块，PITR完整包还要批准的全实例范围/用户授权/连续完整binlog；Nacos真实存储形态/库与签署配置水位单独核定，不默认拷贝运行中的Derby文件就具一致恢复。对象版本/manifest/索引水位配套，Key独立故障域加密保管；不能只保密文而丢解密能力。

work AOF是受限运输证据，恢复不能把旧session/执行器或外部已发生结果倒退；先最新可验墓碑/权限/guard/账本/原call/动态凭据，再单writer评审开放。不自动从AOF启动旧任务，不在生产尝试DROP→恢复；恢复演练在出网封锁的隔离实例进行。

7日/4周/6月等旧保留数字仅历史记录，不作为本轮签署政策。实际保留/销毁、RPO/RTO和主备责任按33 EXT12/13/16批准后冻结；不虚构法定期限或零损失承诺。

旧README曾记“3行中文表备份→DROP→恢复”“nginx校验/reload”等，原文和hash保在修改前归档；本轮未复跑、不否定历史发生，也不据其宣布当前全库/财务/隐私/Key/配置/PITR/告警通过。新的实测记录必须含制品/配置/环境hash、批准、精确范围、命令/退出码、验证与失败/回退证据。

## 6. 执行顺序与责任

环境只读盘点→方案/具体制品差异批准→备份可恢复证据→兼容reader/迁移→Secret/签署配置/双realm/八运行单元验证→逐能力业务/故障/质量→容量/告警/恢复签署→单writer放流。任何缺证失败关闭对应准入，保必要原单/费用/墓碑维护；不覆盖新事实回旧库/旧Redis或用HEAD抹在途工作。生产操作与旧资源退役必须另有明确计划批准。

## 7. 隔离验证口令入口叠加（dev/staging，G04）

`compose.app.yml` **刻意不下发任何口令**：`Settings` 的 db/redis 三个口令字段必填无默认，缺则八个应用服务启动即 fail-closed。这是设计而非缺陷。生产入口是 D1 的只读 Secret 挂载装配（`{SR_*_SECRET_ROOT}/{env}/{workload}/bootstrap.json` + `manifest.json`，见 `common/config/bootstrap.py`），且 production 下 `Settings` **直接拒绝** ENV 提供的凭据字段（§58-A 第 4 条禁明文 ENV 绕过）。

dev/staging 隔离验证要起服务时，用叠加文件 [compose.app.isolated.env.yml](compose.app.isolated.env.yml)：八个角色各挂**自己那一份**仓库外 owner-only env 文件，`--env-file` 只做插值，不参与容器 ENV。文件头列了必需的 8 个 `SR_*_ENV_FILE` 与每份文件的最小内容（三个口令 + 无其它键，`Settings` 是 `extra="forbid"`）。

必须承认：该路径把口令注入容器 ENV，**违反部署 §12.3「Secret 不进 ENV」**，因此不属于生产发布路径——生产分支会拒绝这种输入。回退 = 不传第二个 `-f`，基础编排字节不变、缺口令立即恢复 fail-closed。静态对账见 `backend/tests/unit/test_deployment_contract.py` 的 G04 组（含八角色用 compose 真实 environment 还原 `Settings()` 的启动验证）。

## 58-A本地整改现状与生产禁止误用（2026-12-14）

本节是当前制品状态，历史“已验/可运行”不能替代本版验收。用户只批准58-A本地修改/自测/补复制，**未批准SSH或生产部署**。保持21九模块单体/一个sparkrise/8后端14进程18池/13队列；另有两套独立静态站点，不计后端服务数。

1. 三Compose引用同一显式external SR_APP_NETWORK，单机隔离验证先单独批准创建网络；不会由compose自动创建。Web与重任务生产分机仍需实际主机/端点/TLS/私网计划，不能把此单机profile直接当生产拓扑。
2. 后端统一镜像，web仅/healthz存活探针；control/六worker禁用HTTP探针，不冒业务ready。/readyz和worker/control观察、监控告警仍需D1/D2真实验收；容器Running不算通过。
3. 独立客户和console Vue制品由Dockerfile.frontend/admin构建，静态origin无API代理；外层Nginx模板仅替换白名单域/上游变量，两域不同且固定允许路径，真实events禁缓冲，未知Host与内部/跨realm拒绝。SR_TLS_ROOT只读挂载有效双域证书，正式域/DNS/SAN/过期/代理可信网段须B确认；原host-gateway路径停用。此处两域允许路径不是后端Host/Origin授权的替代。
4. deploy/production.env.example只有非敏感插值，不能整份.env传八服务。每workload分别挂Secret/Key根，不能添加明文ENV绕过后宣称生产ready；基础设施旧凭据ENV模式也未获生产认可（D1也不改compose.infra的明文ENV）。**D1本地代码已落地**（common/config/bootstrap.py本地信任根+只读凭据装配、nacos_client.SignedConfigGate验签/版本水位/safe_config值域、lifespan/worker_bootstrap/control/readiness接入、production下Settings直接拒绝ENV凭据；**（2026-12-14补）SignedConfigGate已加周期续期**：默认300s且不超过valid_until前1/3，临时失败有界退避(30s→上限=周期)、安全失败不采用新快照、旧快照只到自己的valid_until；web/control挂常驻续期任务，worker因bridge每任务清残留任务改为任务入口按需续期+过期拒任务；续期周期不可由`sparkrise-bootstrap.v1`配置（31§29.11已冻结字段表，改需v2+reader-first）），但**真实权限/撤销/轮换/过期/失联验收T-CONF01~10与T-SEC01~12仍not_run**，不得以本地单测宣称生产ready。dev/staging隔离验证另用deploy/compose.app.isolated.env.yml（八角色各一份仓库外owner-only env文件，--env-file只插值）；该路径把口令注入容器ENV、违反部署§12.3，生产会被Settings拒绝，不是生产例外。
5. 初始化SQL仅建业务库，不含密码/创建用户/宽授权。既有grants SQL及旧gen_grants不能执行到生产；25§25精确manifest、角色闭包/撤权/TLS/Secret与实际拒绝验证另行批准。runtime_principals脚本只是静态计划检查，不是权限apply。
6. 迁移镜像从仓库根构建：`docker build -f deploy/Dockerfile.migrate ... .`（仅命令说明，本轮未构建）。同步驱动PyMySQL已锁。迁移要求sr_migrate、外部owner-only口令文件SPARKRISE_DB_PASSWORD_FILE、校验CA文件SPARKRISE_DB_SSL_CA_FILE，拒绝原始ENV口令路径；TLS主机名校验默认强制（ssl_check_hostname=true），仅SPARKRISE_DB_SSL_CHECK_HOSTNAME=false且SPARKRISE_ENVIRONMENT显式为dev/staging时放宽（官方镜像自签CA无SAN），生产与未声明环境拒绝、CA文件仍必填；在线在stamp/upgrade前核185表/字段类型NULL/PK/必要索引/FK，离线基线拒绝。先安装批准DDL才准标记，不能空库stamp；后续迁移须维护对应版本的校验，不支持凭空autogenerate，不能将当前检查器用于未知未来head。
7. FK生成输入已由archive迁至db/schema/expanded_foreign_keys.json，26仍唯一字段源；`gen_ddl.py --check`不建表。94定义/1790逻辑字段/186规划位置中185激活，迁移预留位置不是遗漏的业务表。
8. backup/restore当前仅plan/本地精确包校验，不执行备份恢复/自动删除。使用方式和剩余PITR、对象Key墓碑账务、离机加密及真恢复门禁唯一[备份README](backup/README.md)§6/7；旧参数拒绝不是生产灾备能力已实现。

A验证只覆盖本地合同/单元、两前端类型/生产构建及DDL静态检查；Docker镜像/nginx -t/真实prefork、MySQL/TLS/页面点击/供应商/告警/恢复均需后续隔离验收。没有Docker不能标容器通过。D1～D4和实际域名/分机/第三方接口资料仍阻生产发布；不承诺零漏洞或已上线。每次发布先冻结digest/SBOM与实际manifest、备份回退证据，再单独批准写入范围。
