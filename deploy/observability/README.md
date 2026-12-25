# 监控五件套与日志监控（`59` 阶段 1/2/3 制品 —— 已在云主机真实运行）

依据：`49` §3~§8、`59` §2.2 白名单 W-01~W-18、`37` §13、`24` §20、`31` §17/§22。

**当前状态（如实，2026-12-15）**：
- 阶段 1 代码侧度量/心跳/鉴权通过与单测；**已在云主机 `47.117.60.42` 真实运行**。
- **阶段 2 已验证**：Prometheus 真实 mTLS 抓到 web 指标（`172.21.0.1:8443` → `/internal/metrics`）、
  Alloy exporter 指标；`promtool check rules` = SUCCESS 8 rules；Grafana 4 看板已注册；
  13 个 `sr_*` 指标在 TSDB；label 干净（无 tenant/user/run/trace）。
- **阶段 3 已完成**（2026-12-15 14:15）：
  - ✅ 规则 **真实故障注入**验证通过：停 `sr-app-w-media` → `SRWorkloadSampleStale` firing →
    Alertmanager 收到（`state: active`，route 到 `sr-critical`）→ 恢复后 `inactive` + 告警清空。
  - ✅ Loki 已起且 ready；Alertmanager 已起（route 配置生效）。
  - ✅ **B1 解决（日志落 .log 卷）**：`Settings` 新增 `log_dir`（默认空）；`lifespan`/`control`/`worker_bootstrap`
    按 `log_dir` 写 `/app/logs/<workload>.log`（`SPARKRISE_LOG_DIR=/app/logs` 由 8 个 env 注入）。
    8 个 workload 日志卷均有 `<workload>.log`（log.v1 JSON）。
  - ✅ **Loki 已收到全部 8 个 workload 日志**（labels：`workload`/`service_name`/`filename`），
    Alloy `loki.source.file` 路径指向真实文件名（worker 卷内是 `worker-*.log`）。
  - ✅ **B3 授权**：`sr_control` 补授 22 张表（workflow_run/workflow_approval + 业务状态表，
    依据 `25` §145/§149「control 须含 sent 未终结 run/provider_call/step/due 恢复」）；
    control 扫描失败归零、`probe_status` 从 degraded 恢复 **ok**（7 个 workload 全 ok）。
    注意：`db/grants/README.md` 仍警示旧 `gen_grants.py` 不作生产执行清单，正式 apply 须另批。
- **阶段 4（2026-12-15 14:35 更新，部分完成）**：
  - ✅ **D-04 只读监控身份**：MySQL `sr_monitor`（`PROCESS, REPLICATION CLIENT` + `SELECT performance_schema.*`，不授业务 SELECT/root）；
    Redis 两实例 `sr_monitor` ACL（只读，`SET` 被拒）；受审 exporter（mysqld_exporter 9104 / redis_exporter 9121+9122），
    `--read-only --cap-drop ALL --no-new-privileges`；Prometheus 3 个 middleware job → **5/5 target up**。
    残余：Redis ACL 内存态（无 `--aclfile`）；`sr_monitor@'%'` host 未收紧；密码文件在主机上、未走只读 Secret 挂载。
  - ✅ **备份恢复演练**：新备份 `obs-config-20261215-142746.tgz`；删 `alloy/config.alloy` → 备份恢复 → 逐字节一致 →
    alloy 重启 → 5/5 target up + Loki 8 workload 日志仍到。
  - ✅ **修复了 B1 引入的 worker 日志自循环**（worker 调 `configure_logging` 的 `StreamHandler(sys.stdout)` 与
    Celery `worker_redirect_stdouts` 形成 `celery.redirected` 无限循环 → 日志卷 70MB/个 + Loki 429）：
    改为只给 root 加 `RotatingFileHandler`（log.v1 formatter），不动 Celery stdout handler；镜像 `obs-20261215e`；
    部署后 429 与新增 redirected 归零。
  - ✅ 修复 nginx DNS 缓存导致 web 重建后 `/internal/metrics` 502（`nginx -s reload`；运维注意：web 重建后需 reload nginx）。
  - ❌ **异域失联探测（R-14）未做**：仅 1 台主机、无第二故障域/外部 uptime 服务（方案见 `deliverables/61` §五）。
  - ❌ **保留/成本/资源签署未签**：待签清单见 `deliverables/61` §二（EXT-12/14/16/17）。
  - ⚠️ 容器 healthy 不等于门禁通过（`49` §7）。
- **B4 未做**：告警接收人/通道未填（Alertmanager `sr-critical/sr-default/sr-info` 均为空 receiver），
  「负责人收到→确认」这一段未验。

## 一、本目录 / 本批次文件

| 路径 | 阶段 | 说明 |
| --- | --- | --- |
| `deploy/compose.observability.yml` | 1（其余 profile 标 2/3） | 五组件编排骨架；独立网络，不进业务默认网络 |
| `deploy/observability/prometheus/prometheus.yml` | 1/2/3 | 抓取 web 私网 mTLS + 每主机 textfile（候选 A）；已接 `rule_files` 与 `alerting`（阶段 3） |
| `deploy/observability/prometheus/rules/sparkrise.rules.yml` | 3 | 指标告警规则 R-01~R-11（8 条，阈值注明出处，待签项已标）；须 `promtool check rules` 校验（本机无 promtool，校验 not_run） |
| `deploy/observability/grafana/provisioning/` | 2 | 数据源（Prometheus/Loki，只读）+ 看板 provider（4 看板） |
| `deploy/observability/grafana/dashboards/` | 2 | 四个看板 JSON（系统与中间件 / API·SSE / 任务·worker·SQL恢复 / AI·外发·备份；「待能力」面板已显式标注） |
| `deploy/observability/loki/loki-config.yml` | 3 | 日志存储、保留 3 天候选、磁盘/摄入上限 |
| `deploy/observability/alertmanager/alertmanager.yml` | 3 | 路由/分组/抑制/静默；接收人占位（真实通道待 33 EXT-14/EXT-16 另批） |
| `deploy/observability/alloy/config.alloy` | 1/3 | 每主机受限采集：textfile（阶段 1）、日志（阶段 3） |
| `deploy/nginx/metrics-internal.conf` | 1 | **模板**：私网 mTLS 虚机 + 用途 header 注入（见 §二） |

代码侧（同批）：

| 文件 | 作用 |
| --- | --- |
| `backend/src/sparkrise/common/observability/metrics.py` | 内存 registry + Prometheus 文本渲染 + ≤256KiB/1s 预算 + 指标登记表 M-01~M-21 + 用户批准新增的连接池 4 条 M-22~M-25（`sr_db_pool_size`/`checked_in`/`checked_out`/`overflow`，复用已有 `db.pool_stats` 快照） |
| `backend/src/sparkrise/common/observability/textfile.py` | 原子替换自身 `.prom`（来源/观测时间/版本/新鲜度）+ 写失败计数 |
| `backend/src/sparkrise/runtime/heartbeat.py` | 10 秒心跳 timer（有界、空闲也更新，不与抓取间隔联动） |
| `backend/src/sparkrise/app/internal_metrics.py` | `GET /internal/metrics` + 三件校验（来源/用途凭据/仅 GET）+ `start/stop_web_heartbeat` |
| `backend/src/sparkrise/app/lifespan.py` | 装配期启动/关闭 web 心跳（`metrics_enabled=False` 时不启线程，仅刷快照） |

连接池导出（用户 2026-12-15 批准）：`sr_db_pool_size` / `sr_db_pool_checked_in` /
`sr_db_pool_checked_out` / `sr_db_pool_overflow`，label 仅 `environment`/`workload`。
**overflow 可能为负**（池未饱和），原样导出不 clamp；没有 engine（DB 未装配）时
不写这组 series，不补 0 假装池在。

## 二、私网 mTLS 接线（唯一接线合同是部署末补充，`31` §22）

链路：`Prometheus（监控私网，客户端证书 telemetry-reader）→ Nginx 私网虚机（独立
listen 8443，仅 GET /internal/metrics，其余 404；清除/覆盖外来代理头；注入
metrics-proxy 用途 header）→ web（只认受审 Nginx 对端地址 + 该 header）`。

仓库里的 `deploy/nginx/metrics-internal.conf` **是模板**，`__SR_METRICS_PROXY_VALUE__`
必须由部署侧从**只读 Secret** 渲染（值不进 Git/Nacos/普通日志，部署 §13 补充）。

`deploy/nginx/nginx.conf` 里只有一行 glob include：
`include /etc/nginx/conf.d/metrics-internal.d/*.conf;`
目录为空时 nginx 照常启动，**公网两个虚机的 404 拒绝行为不变**。

nginx 侧基础设施改动**已接线**（`compose.infra.yml`，用户 2026-12-15 批准覆盖原 §2.2 白名单）：

1. 渲染后的 `metrics-internal.conf` 挂到 `/etc/nginx/conf.d/metrics-internal.d/`
   —— `SR_METRICS_NGINX_CONF` 可覆盖源文件（默认 `./nginx/metrics-internal.conf`）
2. 私网发布 8443（**只绑私网/回环地址**：`SR_METRICS_BIND`，默认 `127.0.0.1`，不绑 `0.0.0.0`）
3. `telemetry-ca.pem` 只读挂到 `/etc/nginx/certs/telemetry-ca.pem`
   —— 由既有 `${SR_TLS_ROOT}` 目录提供

**仍待部署侧**：把 `__SR_METRICS_PROXY_VALUE__` 渲染为只读 Secret 的实际值
（未渲染 = 字面量不匹配，抓取被 403 拒绝，fail-closed 不会静默放行）。

web 侧对应配置（`Settings`，`extra="forbid"` 下已显式声明，默认**安全关闭**）：

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `SPARKRISE_METRICS_ENABLED` | `false` | 关 = 端点 404、不写 `.prom`、不启心跳线程 |
| `SPARKRISE_METRICS_TEXTFILE_DIR` | 空 | control/六 worker 父进程的 `.prom` 目录；空 = 不写文件 |
| `SPARKRISE_METRICS_STALE_SECONDS` | `30` | 新鲜度阈值 = 3×10 秒心跳（`59` D-07） |
| `SPARKRISE_METRICS_PROXY_HEADER_NAME` | `x-metrics-proxy` | 受审 Nginx 注入的用途 header 名 |
| `SPARKRISE_METRICS_PROXY_HEADER_VALUE` | 空 | 用途凭据（Secret 引用；空 = 一律 403） |
| `SPARKRISE_METRICS_TRUSTED_PROXY_CIDRS` | 空 | 受审 Nginx 来源地址白名单（逗号分隔 IP/CIDR）；空 = 拒一切 |

## 三、本批次已知缺口（已放行，仍须复核的点照实说）

`web` 的认证守卫中间件（`app/middleware/auth_guard.py`）要求**非公开路径**必须有客户
会话，而 `/internal/metrics` 走的是"受审 Nginx 来源 + metrics-proxy 用途 header"，
不是客户会话。初版实测（离线，`httpx` 打到 `sparkrise.app.main:app`）确实被拦：

- 装配未完成（会话服务未就绪）→ `503 E0007 认证服务未就绪`
- 装配完成 → `401 E0002 请先登录`

**已修**：`app/middleware/public_paths.py` 的 `PUBLIC_EXACT`（**精确路径**，不是前缀）
增加 `"/internal/metrics"`；回归守卫见 `tests/unit/test_public_paths.py`
`test_internal_metrics_is_public_exact`（断言 `/internal/metrics` 公开、
`/internal/metrics/other` 不公开）。复测：正确 header 200、缺 header 403、
未启用 404、无客户会话不再 401/503，载荷 ≤256KiB。

该文件原有他人在途改动（`registrations` 相关），本次只**追加一条**，未触碰他人改动；
提交时按 `AGENTS.md` 三道闸门逐件 `git add` 并核对 `git diff --cached --stat`。

## 四、权限边界（硬）

- Alloy：只读 8 个日志卷 + textfile 目录；**无** Docker socket、宿主根、业务卷、
  DB/模型 Secret（`49` §3、`37` §13.3）。取不到的系统统计报 unknown，不补 0。
- Prometheus：只做 pull；**不启用** remote-write receiver（`49` §4 原文：该 receiver
  默认不假定已启用）。候选 A（Alloy textfile exporter → Prometheus 直抓）先做，
  候选 B 只在 A 实测不可行时评估（`59` D-02）。
- 原始监控端口只绑私网/回环，**不公网可达**；Grafana受认证HTTPS独立UI例外见第十节；`/internal/metrics` 不经公网虚机或
  console 万能代理（部署 §4）。
- 只读 MySQL/Redis 监控身份**不在本批次**（需独立 DDL 批准，`59` D-04）。
- 应用侧：worker **父进程 DB 连接恒为 0**；心跳只读内存 + 一个 pid 证据文件。

## 五、保留与轮转（上限先写死，不留"以后再说"）

| 类别 | 上限 | 依据 |
| --- | --- | --- |
| 应用日志文件 | 20MiB × 3 代 / workload（已有） | `37` §13.1 |
| 应用日志内存队列 | 256 条，满则丢 debug/info 并计 `sr_log_dropped_total` | `37` §13.1 |
| TSDB | retention 7 天（测试候选）+ 卷容量上限，**先到上限先删** | `59` D-06 |
| Loki | 保留 3 天（测试候选）+ 硬磁盘上限；超限先丢信息级并告警 | `59` D-06 |
| `.prom` | 全量重写、单文件上限 64KiB（超限宁可不写并计数） | 本批次代码 |
| WAL | 仅候选 B 需要；本批次不启用 remote-write，故无 WAL | `49` §4 |

测试期数值是**候选**，不是生产政策；生产保留按 `33` EXT-12/EXT-16 签署。

## 六、退避与失效语义（抓不到就说抓不到）

- 写方停写：`.prom` 内容与 `sr_workload_sample_timestamp_seconds` 一起停住 →
  由 Prometheus 规则 `time() - ts > 30` 判 stale（`59` §3.2 / D-07）。
- 文件被删/写不下去：series 消失 → `absent()` 兜底。
- **禁止**：在 textfile 里写"age/健康分"；过期就删文件当唯一手段；unknown/stale 补 0。
- 心跳 10 秒**不因**抓取间隔 15~30 秒改成 30 秒（`49` §6 / D-16）。

## 七、回退

1. PoC 制品只放隔离环境，不先改生产制品。
2. 代码侧全部由 `SPARKRISE_METRICS_ENABLED=false` 关闭（默认值即关）：端点 404、
   不写文件、不启线程；关闭后应用侧无行为差异。
3. Nginx 侧：删掉 glob 目录里的 `metrics-internal.conf` 即回到"只有两个公网虚机"
   的状态，无需改 `nginx.conf`。
4. 关闭Grafana公网仅按部署README第12节、同一项目/组合文件停止`grafana-entry`，
   保留私网监控和持久化数据。整栈停机另审，不能用`docker compose down`代替单入口回退。

## 八、备份归属（`59` D-12 = b）

监控配置备份**不在本批次**：重点备份规则/看板/通知配置（`49` §4），不备份全量
永存遥测。清单先记在这里，纳入 `deploy/backup/*` 改造时一起做：

- `observability/prometheus/prometheus.yml` + `prometheus/rules/*.rules.yml`
- `observability/alertmanager/alertmanager.yml`（通知凭据用仓库外 Secret 引用）
- `observability/loki/loki-config.yml`
- `observability/alloy/config.alloy`
- `observability/grafana/provisioning/` + `dashboards/*.json`
- 证书与凭据的**到期与轮换告警**（不含值）

## 九、演练与验收（阶段 1 对应用例）

| 用例 | 内容 | 期望 |
| --- | --- | --- |
| T-1 | 强杀执行子，父存活 | `sr_worker_child_alive==0` 且 `probe_status!=ok` |
| T-2 | 停止更新 textfile | 30s 内 stale 规则 FIRING；看板显示 stale/null，不显示 0 |
| T-3 | 删除一个指标源文件 | `absent()` 触发，显示失联 |
| T-4 | Alloy 断网/停 | `up==0` 或目标 stale，不把最后值当健康 |
| T-5 | 合成敏感串走全链路 | 0 命中（logger 关键词 0 命中不单独当验收） |
| T-6 | 磁盘配额打满 | 有上限、丢弃计数增长、业务请求不被拖垮 |
| T-7 | 错误证书 / 公网访问 `/internal/metrics` | 拒绝（403/444/404），无泄漏 |
| T-8 | 用 telemetry-reader 身份调业务/管理 API | 拒绝 |
| T-9 | 抓取行为 | 单次 ≤256KiB/1s；抓取期间业务表查询数不增加 |

单元测试（离线，不代表真实验收）：`backend/tests/unit/test_metrics_registry.py`、
`test_textfile_freshness.py`、`test_internal_metrics_auth.py`、
`test_nginx_metrics_contract.py`。

## 十、Grafana公网IP运维入口

**2026-12-15：Grafana13.4.0及独立入口已部署，公网TLS、原生登录和指标/日志查询通过；浏览器逐页点击尚未完成。** 访问 **https://47.117.60.42:8444/**，仅受权平台运维使用独立Grafana账号。无来源IP限制、无MFA是当前明确残余，不向客户提供账号。

当前配置、固定镜像/外部材料、CA指纹/期限、账号交付、精确Compose命令和回退见[部署README第12节](../README.md#12-grafana公网运维入口)。制品：[公网叠加](../compose.grafana-public.yml)、[独立入口](../nginx/grafana-public.nginx.conf)、[Grafana INI](grafana/grafana-public.ini)、[非敏感参数示例](../grafana-public.env.example)。此路径是新增的受认证TLS UI例外；Prometheus/Loki/Alertmanager/Alloy原始端口及内部metrics仍不公网开放。

Grafana使用独立新SQLite卷、安全随机持久Key和新管理员；4看板/2数据源由原文件加载，不导入旧账号/会话/密文。业务MySQL/Redis、Prometheus时序卷、Loki日志卷不变；旧Grafana卷只暂留回退。秘密各按UID只读挂载，不入ENV/Nacos/Git。

客户端先核专用公共CA指纹和信任，再登录。当前外部冻结CA校验通过，但既有Chrome仍提示“不安全”，不在告警页面输入口令。Chrome/IAB显示登录页，登录后的实际点击因信任状态及自动化超时尚未通过。不要把独立HTTP会话验证写成页面点击通过。

查看路径：Dashboards→SparkRise→4看板；Explore→Prometheus→`up`，Explore→Loki→选择`workload`/时间范围查询日志。本次真实公网查询Prometheus返回5series、Loki返回1条日志；匿名401、4看板详情/2数据源、原生登录/注销、旧会话失效通过。服务器内另有23项真实TLS安全验证通过。查不到数据仍记缺口，不能补0冒健康，不能据此关闭上文告警接收、异域失联、保留/资源等遗留项。

紧急只用同一项目和组合文件停止`grafana-entry`，必要时精确撤销8444规则，保留私网采集/存储；不执行整栈down/down-v。版本回退使用旧镜像+原卷/配置的私网实例，不能旧镜像读新库。完整说明在部署README，不依赖未提交设计文档或工作日志。
