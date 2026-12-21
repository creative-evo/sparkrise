# SparkRise 部署说明

本文面向完整Git检出，说明当前Docker Compose制品的职责、配置输入、操作顺序与验收边界。仓库内文件引用仅指向已纳入Git的文件；不依赖本地设计目录、工作日志或历史归档。真实环境参数、证书、Secret和批准的配置快照由运维在仓库外提供。

以下命令均从仓库根目录执行，仅是操作说明。本次文档更新未构建镜像、连接服务器或执行部署；当前制品不能据此认定已通过生产验收。

## 1. 架构与部署拓扑

- 后端为九模块的模块化单体，同一后端镜像运行1个web、1个control和6个Celery prefork worker；不是按模块拆成微服务。
- 8个后端应用服务、14个业务OS进程、6个执行槽，13个固定Celery队列。数据库池上限web4、control2、六个执行子各2，共18；worker父进程0、overflow0，运维连接另计。
- 客户前端和管理前端分别构建，由两个静态Nginx容器提供页面；不计入8个后端服务。
- MySQL使用单业务库`sparkrise`；Redis为cache/work两实例，均noeviction，work承载Celery Broker并使用AOF。SQL中的原任务、租约、回执和账本是业务真值。
- Nacos只承载非敏感运行配置和SecretRef，不承担服务注册发现，不保存密钥值。Qdrant用于向量检索，MinIO用于私有对象存储。
- 首期使用Docker Compose；Kubernetes为后续演进方向。生产要求Web与重任务分机，当前单机共享网络配置只用于隔离验证或作为按主机拆分的输入，不能直接视为生产分机部署已完成。

## 2. 仓库内部署文件

| 文件 | 职责 |
| --- | --- |
| [compose.app.yml](compose.app.yml) | 8个后端应用服务和客户/管理两套静态站点 |
| [compose.infra.yml](compose.infra.yml) | MySQL、入口Nginx、Nacos、Qdrant、MinIO |
| [compose.redis-target.yml](compose.redis-target.yml) | 独立project的cache/work两Redis实例与卷 |
| [compose.app.isolated.env.yml](compose.app.isolated.env.yml) | 仅dev/staging隔离验证用的按角色ENV叠加，不属于生产凭据路径 |
| [production.env.example](production.env.example) | 非敏感Compose插值模板，空值必须按环境补齐 |
| [后端Dockerfile](../backend/Dockerfile) | 同版本后端应用镜像 |
| [客户前端Dockerfile](Dockerfile.frontend) / [管理端Dockerfile](Dockerfile.admin) | 两套独立Vue静态镜像 |
| [迁移Dockerfile](Dockerfile.migrate) | 带锁依赖、冻结DDL和Alembic的独立迁移镜像 |
| [入口Nginx](nginx/nginx.conf)、[普通代理](nginx/proxy-common.conf)、[SSE代理](nginx/proxy-sse.conf) | 双Host允许路径、TLS、代理头与事件流 |
| [客户静态配置](web-nginx/default.conf) / [管理静态配置](admin-nginx/default.conf) | 各自History fallback与静态缓存，不旁路代理API |
| [初始化SQL](init/mysql/01-create-domains.sql) | 仅创建业务库，不包含密码、运行账号或宽授权 |
| [备份与恢复说明](backup/README.md) | 当前脚本能力、完整灾备目标与恢复限制 |

不要从旧工作目录拼装缺失文件。使用隔离叠加或新启动代码前，先确认它们与同一Git版本配套；本机存在但未提交的文件不作为发布依赖。

## 3. 发布前准备

| 项目 | 必须明确的输入 |
| --- | --- |
| 主机与资源 | Linux主机清单、Web/重任务分工、CPU/RAM/磁盘、私网互通、时钟与维护窗口 |
| 制品 | release ID、后端/两前端/迁移镜像及digest、锁文件版本，保可用的兼容回退制品 |
| 域名与TLS | 不同的客户与console域名、DNS、覆盖两域的证书、到期与轮换安排 |
| 数据设施 | MySQL/Redis/Qdrant/对象存储/Nacos的实际端点、环境隔离、最小权限与持久化位置 |
| 安全材料 | 按workload的Secret/Key只读目录、引导与授权manifest、信任公钥、用途与版本 |
| 恢复和值守 | 可用备份与隔离恢复证据、原调用对账、监控采集/告警送达、值班与回退责任 |

现有资源先盘点：project、容器、网络、卷和数据库归属不清时，不直接全量up/down、清库、重建卷或覆盖数据。

## 4. Compose参数与网络

将[模板](production.env.example)中的非敏感值保存到仓库外受控文件，例如由运维指定的绝对路径。`--env-file`只用于Compose插值，不会自动把文件全部注入容器，也不会自动导入当前shell。

重点参数：

| 参数 | 含义 |
| --- | --- |
| `SPARKRISE_ENVIRONMENT` / `SPARKRISE_RELEASE_ID` | 生产显式为production及已冻结release |
| `SR_IMAGE` / `SR_FRONTEND_IMAGE` / `SR_ADMIN_IMAGE` | 对应发布镜像，不以默认0.1.0或漂移tag代发布冻结 |
| `SR_APP_NETWORK` | 各Compose共同引用的显式external网络；须预先核验并单独批准创建 |
| `SR_CUSTOMER_HOST` / `SR_CONSOLE_HOST` | 两个不同DNS主机名，不含协议或路径 |
| `SR_TLS_ROOT` | 仓库外TLS目录；容器内固定读取fullchain.pem和privkey.pem |
| `SR_WEB_UPSTREAM` / `SR_CUSTOMER_UPSTREAM` / `SR_CONSOLE_UPSTREAM` | 入口转发的host:port；默认容器DNS仅适用于同一宿主网络 |
| `SPARKRISE_DB_*`、`SPARKRISE_REDIS_*`、对象/Qdrant端点 | 该主机实际可达的服务地址；口令不放进生产插值文件 |
| 各角色`SR_*_SECRET_ROOT` / `SR_*_KEY_ROOT` | 不同workload的仓库外目录；分别只读映射到/run/sparkrise/secrets与/run/sparkrise/keys |

多个宿主上相同的Docker bridge网络名不会创建跨机网络。分机必须使用受审私网DNS/IP、TLS和防火墙规则；只有在同宿主共享网络时，web:8000等服务名才可直接使用。

### 配置检查

先在shell显式设置非敏感路径变量`SR_ENV_FILE`，然后：

```bash
: "${SR_ENV_FILE:?set an absolute path to the reviewed Compose interpolation file}"
docker compose --env-file "$SR_ENV_FILE" -f deploy/compose.app.yml config --quiet
docker compose --env-file "$SR_ENV_FILE" -f deploy/compose.redis-target.yml config --quiet
```

基础设施文件也要独立检查，但它当前仍要求若干敏感ENV，限制见第6节。使用`config --quiet`避免把插值后的凭据打印到普通终端日志；语法/插值通过不代表网络、权限、证书或业务ready。

## 5. 生产Secret与签署配置

当前应用生产分支已有本地引导/只读Secret与签署配置加载实现：[启动引导](../backend/src/sparkrise/common/config/bootstrap.py)、[Secret/Key读取](../backend/src/sparkrise/common/secrets/file_ports.py)、[Nacos配置与验签](../backend/src/sparkrise/common/config/nacos_client.py)。真实只读权限、撤销轮换、证书与失联仍须验收。

每个workload在挂载内按`production/<workload>/`读取材料：

- `bootstrap.json`：schema_version为sparkrise-bootstrap.v1，绑定environment/workload/application；含nacos绑定、trust和credential_refs，不含Secret值。
- `manifest.json`：批准的alias/version、用途和读取限制；SecretRef仅有alias/version，引用不等于授予读取权限。
- Secret实际版本文件由受控运维交付，路径与FileSecretPort约定相符；私有事件HMAC、任务签名与Token加密Key分用途，不复用数据库口令。

当前生产引导要求db_password、redis_cache_password、redis_work_password、object_access_key、object_secret_key、nacos_username、nacos_password的有效引用；llm_api_key是可选能力凭据，只向实际需要的workload分配。各角色的账号和对象权限仍必须最小化，不能全部使用root或全权Key。

生产启动拒绝通过SPARKRISE凭据环境变量绕过文件加载；不使用隔离ENV叠加。Nacos端点由本地引导固定，必须HTTPS、非public namespace且有认证；验签kid/公钥来自本地信任根，内网自签CA需通过受审引用提供。Nacos返回的地址/脚本不能自行扩大出网或权限。

签署配置须有正确环境、应用、版本、hash、签名与有效期；当前实现有续期/有效期守卫。Web/control持续续期，worker按任务入口检查和按需续期；不能把过期快照永久作为新准入依据。具体续期行为以同版本源码和测试核对，不在bootstrap v1擅加未注册字段。

## 6. 当前基础设施制品的生产限制

[compose.infra.yml](compose.infra.yml)仍通过ENV给MySQL/Nacos/MinIO提供部分凭据；[Redis编排](compose.redis-target.yml)仍含口令插值。这些制品**尚不能作为符合生产只读Secret目标的一键配置**，应用生产分支已支持文件凭据不等于整个基础设施也已适配。

此外，基础Nacos服务未直接提供生产所需的受审HTTPS入口。必须先完成并验收私网TLS/认证端点和凭据交付方式，或接入已有合规基础设施；不能改bootstrap为HTTP、补明文ENV、关闭校验来消除启动错误。

生产Web与重任务分机还需冻结每主机服务选择、镜像、端点/网络、资源和挂载。当前文件没有完整的生产分机执行清单，不给出把8个后端全部混部的一键生产命令。上述缺口未闭合前，保持未准入状态，不将容器Running当验收通过。

## 7. 镜像构建

在构建端显式设置受审的镜像名称；以下变量不会由Compose插值文件自动进入shell：

```bash
: "${SR_IMAGE:?set backend image}"
: "${SR_FRONTEND_IMAGE:?set customer frontend image}"
: "${SR_ADMIN_IMAGE:?set console frontend image}"
: "${SR_MIGRATION_IMAGE:?set migration image}"
docker build -f backend/Dockerfile -t "$SR_IMAGE" backend
docker build -f deploy/Dockerfile.frontend -t "$SR_FRONTEND_IMAGE" frontend
docker build -f deploy/Dockerfile.admin -t "$SR_ADMIN_IMAGE" admin-frontend
docker build -f deploy/Dockerfile.migrate -t "$SR_MIGRATION_IMAGE" .
```

后端用Python3.12与uv.lock；两端用Node22.22.1与各自package-lock。两套前端Dockerfile包含COPY tests，不能通过忽略测试目录缩减输入。构建成功后仍需冻结实际digest、审查依赖/镜像与运行用户，并在Linux验证真实prefork行为。

## 8. 数据库与初始化

首次安装在已批准目标上依次安装冻结的[DB-01](../db/ddl-DB-01.sql)、[DB-02](../db/ddl-DB-02.sql)、[DB-03](../db/ddl-DB-03.sql)、[DB-04](../db/ddl-DB-04.sql)及[外键补齐SQL](../db/ddl-99-finalize.sql)。当前基线核185张激活表，不把预留导入位置当一期缺表；已有业务库不能重放初始化、清库或以重启数据库代迁移。

迁移入口为[Alembic配置](../db/alembic.ini)和[迁移校验代码](../db/migrations/env.py)：

- 只用sr_migrate和sparkrise，不能用应用运行身份或root代替。
- 口令由仓库外SPARKRISE_DB_PASSWORD_FILE提供，TLS CA由SPARKRISE_DB_SSL_CA_FILE提供；生产必须校验证书链与主机名。
- 仅显式dev/staging可按代码允许的SPARKRISE_DB_SSL_CHECK_HOSTNAME=false放宽主机名比对，CA仍必需；不作为生产豁免。
- stamp和upgrade都会先核既有表/列类型/NULL/PK/必要索引/FK，空库或不匹配不能盖章；离线模式不能证明基线完整。

[运行身份计划校验器](../backend/tools/bootstrap/runtime_principals.py)只校验计划，不连接数据库或apply授权；建号/精确表列grant/撤旧宽权限需独立批准与真实正反验证。[权限目录说明](../db/grants/README.md)已标明旧宽授权SQL不能作为生产执行清单，不能整目录批量执行。

## 9. dev/staging隔离验证

[ENV叠加文件](compose.app.isolated.env.yml)只向8个角色分别添加仓库外ENV文件。需要提供：

`SR_WEB_ENV_FILE`、`SR_CONTROL_ENV_FILE`、`SR_W_IC_ENV_FILE`、`SR_W_IP_ENV_FILE`、`SR_W_BC_ENV_FILE`、`SR_W_BP_ENV_FILE`、`SR_W_MEDIA_ENV_FILE`、`SR_W_INT_ENV_FILE`。

每份文件至少含该角色的数据库口令、cache口令和work口令；其它启用能力依当前Settings要求提供。文件owner-only、绝对路径，不放Git，不把多角色全权口令合成一份。基础编排的Secret/Key只读挂载仍然需要，叠加不会替代私有事件/签名等材料。

```bash
: "${SR_ISOLATED_ENV_FILE:?set reviewed dev/staging interpolation file}"
docker compose --env-file "$SR_ISOLATED_ENV_FILE" \
  -f deploy/compose.app.yml -f deploy/compose.app.isolated.env.yml config --quiet
```

该路径将口令放进容器ENV，只适用于已批准的隔离环境；production会拒绝，不能靠改environment标签连接真实生产来绕过。当前业务库名固定sparkrise，隔离需要独立实例/网络/对象和合成材料，不能仅设dev却仍连接生产同名库。

## 10. 启动顺序与验收

以下是生产计划必须具化并批准的顺序，不是已执行记录：

1. 盘点实际主机、现存数据/卷、网络和运行写入者，验证可恢复备份。
2. 准备基础设施、私网TLS/ACL、Nacos签署快照和每角色只读材料；先闭合第6节限制。
3. 以独立运维身份完成必要DDL/权限/迁移，记录schema版本与真实拒绝用例。
4. 按分机清单部署同版Web/control/worker及两静态站点，确认13队列映射、18池预算和无旧writer并跑。
5. 启动或切换入口Nginx，验证两个Host、证书、允许路径、真实events路径SSE、代理头与源站防绕过。
6. 验证身份/CSRF/当前授权、私聊本人隔离、报价与原调用/费用、产物交付、异步恢复、监控告警与隔离恢复，再逐能力开放。

/healthz仅说明Web存活；/readyz只验证已装配必要依赖。worker/control的进程存活不能代表模型、队列、权限和整站业务ready。必须测Linux prefork子进程/断线/丢响应，不能用eager、Mock或Windows单进程替代。

Compose查看可使用`ps`和受控日志，但不得把渲染后的配置、凭据或用户正文粘贴进普通报告。当前仓库没有完整监控栈/告警送达与真恢复的发布证明，这些仍是放流前条件。监控端点只允许受审监控私网与telemetry身份/mTLS，入口和Web均需校验，客户/console公网不开放内部指标；不能以IP允许列表替代身份验证，也不额外占用18个应用池预算。

媒体、ASR和浏览器/HTML渲染只能进入固定受限Job，限制CPU/内存/时间/文件量，禁止任意网络与Secret挂载，不把Web进程或宿主Docker socket当执行沙箱。当前还须补齐或核验对应受控执行制品；外部AI由独立HTTP/API交付时，同样要取得幂等/查原单、隐私与执行隔离的能力合同，不能靠名称认定已具备。

应用来源校验、部分依赖故障下限流、收费外呼幂等、产物保存失败与原调用对账，须随最终修复版本做反例验收。部署配置通过不能覆盖业务代码的未解决问题。

## 11. 备份、恢复与回退

[backup.sh](backup/backup.sh)和[restore.sh](backup/restore.sh)当前只支持计划与本地制品校验：

```bash
bash deploy/backup/backup.sh --plan
bash deploy/backup/restore.sh --plan
```

制品验证须精确包目录、backup_id和独立批准manifest SHA；restore验证还需isolated-目标ID与批准白名单。参数和完整边界见[备份说明](backup/README.md)。校验成功不表示真实恢复，旧执行参数被拒绝；当前不能用它们制作或恢复生产备份，也没有已实现的连续binlog/PITR闭环。

正式灾备需业务一致快照、完整日志连续性、对象/Key/墓碑/权限/账本/原调用水位、加密离机与同版本隔离真恢复。共享MySQL实例不能只备业务库后盲回放其他库日志；Nacos存储也须一致导出，不能热拷Derby当恢复证明。

发布失败先关闭受影响新准入、保留原单和账务/删除维护，排空或按原lease恢复，再切换已验证兼容制品。已有新账本、Token、墓碑或外部费用后，不用旧库/旧Redis覆盖新事实；不执行down -v、FLUSHALL或自动清理备份。回退方案必须能找到对应镜像、schema、配置和Key版本，不能只说回到HEAD。

## 12. brandvault AI 服务（可选，2026-12-21）

镜头级素材解析、素材检索（`AS-15`）、实拍混剪出片（`production.render`）由内网 brandvault 服务提供，代码在 `creative-evo/content-marketing-agent`，接口说明见该仓库 `docs/sparkrise-integration.md`。

| 步骤 | 做法 |
| --- | --- |
| 构建镜像 | 在 content-marketing-agent 仓库根目录 `docker build -t brandvault:<git-sha> .`（不用 latest） |
| 准备令牌 | 随机 32 字节以上写入宿主文件（0400），路径填 `BRANDVAULT_TOKEN_FILE`；同一值作为 D1 bootstrap 凭据 `brandvault_api_token` 发布给 web 与 worker-media |
| 启动 | `BRANDVAULT_IMAGE=brandvault:<git-sha> docker compose -f compose.brandvault.yml up -d` |
| 接入 | `SPARKRISE_BRANDVAULT_BASE_URL=http://sr-app-brandvault:8080`，重启 web 与 worker-media |
| 回退 | `SPARKRISE_BRANDVAULT_BASE_URL` 置空并重启 web 与 worker-media：AS-15 恢复 503、出片恢复本机 ffmpeg、素材不再同步；brandvault 数据卷保留 |

接入后的行为：

- 素材解析（`asset.parse`）额外把版本交给 brandvault（异步，失败只记日志，不影响本解析）。品牌取素材所属节点最近的带品牌档案的祖先；许可取该版本最新一条 `asset_asset_license`，只有 `status=valid` 才传——无有效许可的素材能入库，但**检索不到、进不了成片**。
- `AS-15` 必须带 `brand_id`（品牌节点），命中带 `chunk_id / kind / start_ts / end_ts / text`（秒）；以图搜图、按标签/日期过滤暂不支持，显式报错。
- 出片：`request_id = sr-render-<task_id>`，worker 重投不会重复渲染；成片与出片凭证写入 `artifacts/{tenant}/production/render/{task}/video.mp4` 与 `manifest.json`；结算点数 = 冻结点数，`billing_command_id = render:<task_id>`。
- 服务端写对象（`put_object`）改为按内网端点 `SPARKRISE_OBJECT_ENDPOINT` 签名（与 `head_object` 一致），不再绕公网端点。
