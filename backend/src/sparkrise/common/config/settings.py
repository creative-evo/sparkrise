"""运行配置加载（唯一入口）。

依据：
- `docs/DEPLOYMENT-GUIDE.md` §12.1：Secret（DSN/口令/Token）来自只读挂载或本地 .env，
  **不进 Nacos、不进镜像、不进 Git**；Nacos 只存非敏感运行参数与 SecretRef
- `docs/DEPLOYMENT-GUIDE.md` §12.2：Nacos 不可用时 **fail-closed**（无有效快照拒绝业务）
- `31` §22：RuntimeConfigReleaseV1 的 schema / hash / 签名 / 环境绑定
- `24` §15.1：8 应用服务的 DB 池上限（web 4 / control 2 / 每 worker 子 2 / 父 0）
- `24` §22：Celery ``global_keyprefix`` 固定 ``sr:celery:v1:{environment}:``

设计原则：
1. **单一来源**：所有环境变量经本模块解析，业务代码不直接读 ``os.environ``
2. **启动即校验**：缺失必填项直接 fail-closed，不等到首次请求才炸
3. **Secret 与配置分离**：本模块只管「从哪读」，不管「密钥怎么加密」
4. **不打印敏感值**：``__repr__`` 与日志脱敏
"""

from __future__ import annotations

import os
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    """环境标识（`24` §22：``global_keyprefix`` 的 environment 只允许这三值）。"""

    DEV = "dev"
    STAGING = "staging"
    PRODUCTION = "production"


class Workload(StrEnum):
    """8 个应用服务（`24` §15.1 + `31` §612 ObservationV3 的 workload 枚举）。"""

    WEB = "web"
    CONTROL = "control"
    WORKER_INTERACTIVE_COORDINATOR = "worker-interactive-coordinator"
    WORKER_INTERACTIVE_PROVIDER = "worker-interactive-provider"
    WORKER_BATCH_COORDINATOR = "worker-batch-coordinator"
    WORKER_BATCH_PROVIDER = "worker-batch-provider"
    WORKER_MEDIA = "worker-media"
    WORKER_INTEGRATION = "worker-integration"


#: 每个 workload 的应用 DB 池上限（`24` §15.1）。
#: worker 的值指**子进程**池；父进程恒为 0（父不创建 Engine/Session）。
DB_POOL_BY_WORKLOAD: dict[Workload, int] = {
    Workload.WEB: 4,
    Workload.CONTROL: 2,
    Workload.WORKER_INTERACTIVE_COORDINATOR: 2,
    Workload.WORKER_INTERACTIVE_PROVIDER: 2,
    Workload.WORKER_BATCH_COORDINATOR: 2,
    Workload.WORKER_BATCH_PROVIDER: 2,
    Workload.WORKER_MEDIA: 2,
    Workload.WORKER_INTEGRATION: 2,
}


class Settings(BaseSettings):
    """全部运行配置。字段名即环境变量名（``SPARKRISE_`` 前缀）。"""

    model_config = SettingsConfigDict(
        env_prefix="SPARKRISE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="forbid",  # 未知变量直接报错，防拼写错误导致静默走默认值
        case_sensitive=False,
    )

    # ---- 1. 运行环境 ----
    environment: Environment = Environment.DEV
    release_id: str = Field(min_length=1, max_length=64)
    application: str = "sparkrise"

    # ---- 2. MySQL ----
    db_host: str = "127.0.0.1"
    db_port: int = Field(default=3306, ge=1, le=65535)
    db_name: str = "sparkrise"
    db_user: str = Field(min_length=1)
    db_password: SecretStr
    db_pool_size: int = Field(default=4, ge=1, le=32)
    db_max_overflow: int = Field(default=0, ge=0, le=0)  # 24 §15.1：overflow 恒 0
    db_pool_timeout: int = Field(default=10, ge=1, le=60)
    db_pool_recycle: int = Field(default=1800, ge=60)
    #: MySQL 服务端 CA 文件路径（非敏感 FILE 引用，部署 §12.3 允许走 ENV）。
    #: 留空 = 不启用 TLS 参数（dev/隧道场景）；REQUIRE SSL 账号必须给出。
    db_ssl_ca_file: str = ""

    # ---- 3. Redis ----
    redis_cache_host: str = "127.0.0.1"
    redis_cache_port: int = Field(default=6390, ge=1, le=65535)
    redis_cache_password: SecretStr

    redis_work_host: str = "127.0.0.1"
    redis_work_port: int = Field(default=6391, ge=1, le=65535)
    redis_work_password: SecretStr

    celery_global_keyprefix: str = ""

    # ---- 4. Nacos ----
    nacos_server: str = "127.0.0.1:8848"
    nacos_namespace: str = "sparkrise-dev"
    nacos_group: str = "DEFAULT_GROUP"
    nacos_data_id: str = "sparkrise-runtime.v1"
    nacos_username: str = ""
    nacos_password: SecretStr = SecretStr("")
    nacos_failure_mode: Literal["fail_closed", "lkg_only"] = "fail_closed"

    # ---- 5. Qdrant ----
    qdrant_host: str = "127.0.0.1"
    qdrant_port: int = Field(default=6333, ge=1, le=65535)
    qdrant_api_key: SecretStr = SecretStr("")

    # ---- 6. 对象存储 ----
    # 驱动：oss = 阿里云 OSS 原生适配器（66 §8.1/§15.1）；s3 = S3 兼容（MinIO，仅本地开发/旧对象兜底）。
    # 生产统一走 OSS；读旧 MinIO 对象按对象记录的后端路由（见 common/storage 的选址）兜底。
    object_driver: str = "oss"
    object_endpoint: str = "http://127.0.0.1:9000"
    # 浏览器侧预签名 URL 的对外端点（如 https://<host>/s3；留空 = 沿用 object_endpoint）。
    # 部署在容器网络里时 object_endpoint 是内网名（http://sr-minio:9000），浏览器解析不了；
    # 签名时必须用浏览器可达的 host，服务端 head_object 仍走内网端点。
    object_public_endpoint: str = ""
    object_access_key: str = ""
    object_secret_key: SecretStr = SecretStr("")
    object_region: str = "us-east-1"
    object_bucket_asset: str = "sparkrise-assets"
    object_bucket_artifact: str = "sparkrise-artifacts"
    object_bucket_public: str = "sparkrise-public"
    # ---- 6b. 阿里云 OSS 原生适配（object_driver=oss 时使用；66 §8.1/§18.1）----
    # 地域固定 cn-shanghai；服务端默认走内网 endpoint（同地域 ECS），
    # 公网/自定义域名（浏览器直传、播放）通过 object_oss_public_endpoint 单独配置；
    # 签名时就使用最终域名，禁止签后替换主机。
    object_oss_endpoint: str = "https://oss-cn-shanghai-internal.aliyuncs.com"
    object_oss_public_endpoint: str = ""
    # 桶（物理名）：与 MinIO 逻辑别名 asset/artifact/public 一一对应，
    # OSS 侧默认用同名的两个私有桶 + 旧 public（盘点到用途前不新写）。
    object_oss_bucket_asset: str = "sparkrise-assets"
    object_oss_bucket_artifact: str = "sparkrise-artifacts"
    object_oss_bucket_public: str = "sparkrise-public"
    #: 新写驱动灰度（空 = 全量按 object_driver）；租户前缀灰度见 66 §20.1 试点阈值。
    object_oss_pilot_tenants: str = ""


    # ---- 7. Secret / Key 挂载 ----
    secret_root: str = ""
    key_root: str = ""

    # ---- 8. 日志与追踪 ----
    workload: Workload = Workload.WEB
    owner: str = "runtime"
    instance_id: str = "local-1"

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["json", "console"] = "json"
    log_max_bytes: int = Field(default=4096, ge=512, le=65536)
    log_queue_size: int = Field(default=256, ge=16, le=4096)
    log_file_size: int = Field(default=20 * 1024 * 1024, ge=1024 * 1024)
    log_backup_count: int = Field(default=3, ge=1, le=10)
    #: 写日志文件的目录（`37` §13.1「每 workload 独立日志卷」→ compose 挂
    #: /app/logs）。留空 = 只写 stdout（dev 默认仍写 ./logs 兼容旧行为）。
    #: 由部署侧 env 设为 /app/logs 后，Alloy 的 loki.source.file 才能采到
    #: 受控 JSON 行（`59` D-13：不采容器 stdout）。
    log_dir: str = ""
    trace_sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)

    # ---- 9. HTTP ----
    http_host: str = "0.0.0.0"
    http_port: int = Field(default=8000, ge=1, le=65535)
    trusted_proxy_ips: str = "127.0.0.1"

    # ---- 9.1 监控指标（`59` §3.1/§3.2，默认全关）----
    #
    # `extra="forbid"` 下新增环境变量必须先在此声明，否则进程启动即失败。
    # 默认值全部是**安全关闭**：不给默认口令/地址，不开端点也不写文件——
    # 「没配」在运行期表现为明确不可用，而不是"配了但打不通"。
    metrics_enabled: bool = False
    #: 每个 workload 自己的 textfile 目录（如 /run/sparkrise/metrics）；留空 = 不写 .prom
    metrics_textfile_dir: str = ""
    #: 新鲜度阈值，3× 10 秒心跳（`59` D-07）
    metrics_stale_seconds: int = Field(default=30, ge=10, le=600)
    #: 受审 Nginx 注入的用途 header 名与值（值取自只读 Secret，不进日志/repr）
    metrics_proxy_header_name: str = "x-metrics-proxy"
    metrics_proxy_header_value: SecretStr = SecretStr("")
    #: 受审 Nginx 的来源地址白名单（逗号分隔 IP/CIDR）；留空 = 拒绝一切来源
    metrics_trusted_proxy_cidrs: str = ""

    # ---- 9.2 IN-07 建议应用受控开关（默认关闭）----
    #
    # 客户入口（InsightPage.vue）在真实 MySQL/浏览器端到端验收前保持禁用；
    # 后端入口也默认 503（E0011），仅测试/受控环境显式设
    # SPARKRISE_IN07_APPLY_ENABLED=true 才允许进入路由主体（不建 run、不写表）。
    in07_apply_enabled: bool = False

    # ---- 9.3 市场数据（外部供应商，CHG-013；默认全关）----
    #
    # 三个开关全默认 False：总开关 → 供应商装配 → 真实外呼闸。币种/预算
    # 均为「供应商积分」口径，与客户点数分开（bill_to=platform）。
    # 凭据 cmm_api_key 走 bootstrap v2 只读挂载（仅 worker-integration 登记，
    # 31 §29.12）；本字段是注入目标：生产由挂载、dev 由 ENV，生产明文 ENV
    # 由 bootstrap._reject_env_credentials 拒绝。
    market_data_enabled: bool = False
    market_chanmama_enabled: bool = False
    market_chanmama_real_calls_enabled: bool = False
    cmm_api_key: SecretStr = SecretStr("")
    market_pilot_tenant_ids: str = ""
    market_pilot_purposes: str = "discovery,benchmark,assistant"
    market_pilot_total_credits: str = "0"
    market_pilot_tenant_daily_credits: str = "0"
    market_pilot_query_max_credits: str = "0"
    market_max_execute_per_query: int = 1
    market_max_polls: int = 10

    # ---- 9.4 点数功能总开关（用户 2027-01-03：点数功能先不启用）----
    #
    # 默认 False：全部「点数收费入口」跳过定价解析、冻结、结算、释放——
    # 素材解析 AS-16 / 合规检查 AI-06 / 视频生成 PR-01 / 爆款交接 VR-05 均按
    # 「未收费」受理（受理响应 cost_points=0、无预约凭据）；AC-12 报价返回
    # cost_points=0（不拒 503）。点数账户、流水、充值订单、管理端只读查询仍
    # 可使用。设为 true 恢复原有收费逻辑（03 §5 / 31 §12 的 E3002 冻结）。
    points_enabled: bool = False

    # ---- 10. 外部依赖 ----
    provider_alias_llm: str = ""
    provider_alias_embedding: str = ""
    provider_alias_asr: str = ""
    public_base_url: str = "http://127.0.0.1:8000"

    # ---- 10.1 LLM 供应商（OpenAI 兼容端点）----
    #
    # 这四项是 5 个 LLM 能力的**唯一**配置入口（ai.provider / plan.generate /
    # production.generate / viral.analyze / insight.report）。
    #
    # 默认全空 = **显式不可用**：``app/provider_registry.py`` 只在配置齐全时
    # 注册这 5 个能力，未配置则保持未注册，任务层照旧抛
    # ``PortNotConfiguredError``（E0007/503）。这里**不给假默认值**
    # （例如默认 base_url 指向某个公共地址、默认 model 写死 gpt-4o-mini）——
    # 那会让「没配」在运行期表现成「配了但报鉴权失败」，把配置问题伪装成网络问题。
    llm_base_url: str = ""  # 如 https://api.openai.com/v1（不含 /chat/completions）
    llm_api_key: SecretStr = SecretStr("")
    llm_model_default: str = ""  # 如 gpt-4o-mini
    llm_timeout_seconds: float = Field(default=60.0, gt=0, le=600)

    # ---- 11. 媒体/平台类适配器（`app/provider_registry.py` 读这些字段）----
    #
    # 这些字段全部「留空 = 该能力不注册」，`get_port()` 返回 None，
    # 对应任务抛 `PortNotConfiguredError`（显式失败，不伪造结果）。
    # **API Key 一律用 SecretStr**：不进 repr、不进日志、
    # 不进 `safe_summary()`。

    #: ASR（语音转写）服务基址，OpenAI 兼容 `/audio/transcriptions`
    asr_base_url: str = ""
    asr_api_key: SecretStr = SecretStr("")
    #: 向量化服务基址，OpenAI 兼容 `/embeddings`
    embed_base_url: str = ""
    embed_api_key: SecretStr = SecretStr("")
    embed_model: str = ""

    #: ffmpeg 可执行文件（可给绝对路径，避免 worker 容器 PATH 不一致）
    ffmpeg_path: str = "ffmpeg"
    #: 单次渲染硬超时；超时**杀子进程**后抛错，不让 worker 线程被挂住
    render_timeout_seconds: float = Field(default=300.0, gt=0, le=3_600)
    #: 渲染产物落盘目录；留空 = 系统临时目录下的 `sparkrise-render/`
    render_output_dir: str = ""

    #: 平台发布（抖音/小红书/视频号 …）网关基址
    distribution_base_url: str = ""
    distribution_api_key: SecretStr = SecretStr("")
    #: 抖音官方开放平台直连 token（63 号 D4，env:
    #: ``SPARKRISE_DISTRIBUTION_DOUYIN_ACCESS_TOKEN``）。**默认 None = 不配置**：
    #: 官方直连适配器构造即抛 PortNotConfiguredError（fail-closed，不发任何请求）。
    #: 配置后分配器优先注册官方直连，**不再注册网关适配器**（禁止双路同发）。
    distribution_douyin_access_token: SecretStr | None = None
    #: 平台指标拉取网关基址
    insight_sync_base_url: str = ""
    insight_sync_api_key: SecretStr = SecretStr("")
    #: 对话轮次（LLM 编排）网关基址
    conversation_base_url: str = ""
    conversation_api_key: SecretStr = SecretStr("")
    conversation_model: str = ""

    #: 适配器 HTTP 超时（秒）。**必须有上限**：没有超时的外部调用会把
    #: worker 的子进程池占死，一个挂住的供应商就是一次全站生成停滞。
    adapter_http_timeout_seconds: float = Field(default=30.0, gt=0, le=600)

    # ---- 11b. brandvault AI 服务（镜头级入库 / 检索 / 实拍混剪出片）----
    #
    # 内网服务（`content-marketing-agent` 仓库），接口见其 `docs/sparkrise-integration.md`。
    # **基址 + 令牌都非空才启用**；任一为空 = 不启用，行为与接入前一致：
    # AS-15 仍 503、production.render 仍走本机 ffmpeg、素材不同步。
    brandvault_base_url: str = ""  # 如 http://brandvault:8080（不带路径）
    # 精确 HTTPS 对象前缀，未配置时禁用跳转下载。
    brandvault_namespace_id: str = Field(default="", max_length=150)
    brandvault_config_version_id: str = Field(default="", max_length=150)
    brandvault_download_prefix: str = ""
    brandvault_api_token: SecretStr = SecretStr("")
    #: 是否校验 brandvault 服务端 TLS 证书。外部联调（自签证书）时可设 false；
    #: 生产应保持 true 并使用受信 CA 签发证书（66 §18）。仅作用于 brandvault 连接，
    #: 不影响 307 成片下载目标（仍强制 HTTPS + 主机白名单校验）。
    brandvault_verify_ssl: bool = True
    #: 自签证书信任的 CA 文件路径（如 BV 交付包的 server.crt）。非空时优先于
    #: brandvault_verify_ssl，让自签 HTTPS 按证书受信而非直接关闭校验。
    brandvault_ca_bundle: str = ""
    #: 单次 HTTP 调用超时（秒）；渲染是异步的，这里不是渲染时长
    brandvault_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    #: 出片轮询间隔与总上限（秒）。超时 = 可重试失败（同 request_id 重投不会重复渲染）
    brandvault_render_poll_seconds: float = Field(default=2.0, gt=0, le=60)
    #: 上限 780：一次端口调用同步等出片，必须短于 Celery 软时限 840 秒，
    #: 否则软超时打断事件循环，失败分支（退点）可能来不及执行
    brandvault_render_timeout_seconds: float = Field(default=600.0, gt=0, le=780)
    #: 给 brandvault 拉素材用的预签名 GET 有效期（秒）。brandvault 排队后才下载，不能太短
    brandvault_source_url_ttl_seconds: int = Field(default=3600, ge=300, le=43200)

    # ---- 12. 平台 OIDC（console realm；`03` §9.3 / `27` §5）----
    #
    # 这里是 MG-01/MG-02 的**唯一**配置入口。默认全空 = **显式未接线**：
    # ``admin_routes.oidc_start`` 继续返回 503 E0007（`33` EXT-09 是外部
    # 待验证依赖），而不是伪造一个登录成功。
    #
    # 为什么把 authorize/token/jwks 三个端点也做成显式配置，而不是从
    # ``issuer`` 拼 ``/.well-known``：`27:125` 要求「issuer 和 redirect URI
    # 由受审配置固定，不信客户端 URL」——多一次 discovery 请求就多一个
    # 「被中间人改写端点」的面；配置值直接锁定，缺失即不可用。
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr = SecretStr("")
    #: 必须与 IdP 侧登记的 redirect_uri **逐字符相等**（含 scheme/host/path）
    oidc_redirect_uri: str = ""
    oidc_authorize_endpoint: str = ""
    oidc_token_endpoint: str = ""
    oidc_jwks_uri: str = ""
    #: 授权请求的 scope；``openid`` 必须在里面
    oidc_scope: str = "openid profile"
    #: 可选 ``acr_values``（如 ``urn:...:acr:mfa``）。留空 = 不发该参数，
    #: 但**校验侧仍强制 amr 含 MFA**——不能靠 IdP 自愿声明来替代本地校验。
    oidc_acr_values: str = ""
    #: 回调 303 的**默认**站内路径（`state.return_to` 校验不过时回落这里）
    oidc_login_return_path: str = "/tenants"
    oidc_http_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    #: 一次性 state/nonce 的存活时间（秒）。够跳一次 IdP 登录，不宜过长
    oidc_state_ttl_seconds: int = Field(default=600, ge=60, le=3600)
    #: 可接受的 IdP 认证新鲜度（秒）。ID Token 的 ``auth_time`` 超过它就拒绝：
    #: 一个「三小时前的 MFA」不能当成本次登录的 MFA 证据（`27:73` 关键动作
    #: 要求 5 分钟内的 MFA，这里给登录本身留 10 分钟余量）。
    oidc_max_auth_age_seconds: int = Field(default=600, ge=60, le=3600)

    # ---------------- 校验 ----------------

    @field_validator("celery_global_keyprefix")
    @classmethod
    def _check_keyprefix(cls, v: str, info) -> str:
        """``global_keyprefix`` 必须与 environment 一致（`24` §22）。

        留空时由 ``model_validator`` 按 environment 生成默认值。
        """
        if not v:
            return v
        env = info.data.get("environment", Environment.DEV)
        expected = f"sr:celery:v1:{env.value}:"
        if v != expected:
            raise ValueError(
                f"celery_global_keyprefix 必须为 {expected!r}（24 §22：不含 pool/workload/instance）"
            )
        return v

    @model_validator(mode="after")
    def _finalize(self) -> Settings:
        # 1) global_keyprefix 默认按 environment 生成
        if not self.celery_global_keyprefix:
            object.__setattr__(
                self, "celery_global_keyprefix", f"sr:celery:v1:{self.environment.value}:"
            )

        # 2) DB 池必须匹配 workload 预算（24 §15.1），防止有人随手调大
        limit = DB_POOL_BY_WORKLOAD[self.workload]
        if self.db_pool_size > limit:
            raise ValueError(
                f"db_pool_size={self.db_pool_size} 超过 {self.workload.value} 的预算 {limit}"
                f"（24 §15.1）"
            )

        # 2.5) CA 路径给了就必须真的在：配错路径只会在首个连接炸，不如启动期失败
        if self.db_ssl_ca_file and not Path(self.db_ssl_ca_file).is_file():
            raise ValueError("db_ssl_ca_file 指向的 CA 文件不存在")

        # 3) 生产环境不允许用隧道默认端口与空 Secret
        if self.environment is Environment.PRODUCTION:
            if self.secret_root == "" or self.key_root == "":
                raise ValueError(
                    "生产环境必须配置 secret_root 与 key_root（部署 §12.3 只读挂载）"
                )
            # 对象存储密钥也必须在生产强校验里拦住（`UE-storage-02`）：
            # 漏配时 build_object_storage() 会静默回落内存实现——进程正常启动、
            # 健康检查通过、上传 200，但对象只活在那一个进程里，重启即丢，
            # 而库里的 asset/artifact 行仍在。这属于「没配被当成配好了」，
            # 必须在启动期就失败，不能留到运行期让人猜。
            if not self.object_access_key or not self._object_secret_present():
                raise ValueError(
                    "生产环境必须配置 object_access_key 与 object_secret_key"
                    "（缺任一项会静默回落内存实现，多进程互相看不见且重启丢数据）"
                )

        return self

    def _object_secret_present(self) -> bool:
        """``object_secret_key`` 是否真的有值（兼容 SecretStr 与空串）。"""
        secret = self.object_secret_key
        value = secret.get_secret_value() if hasattr(secret, "get_secret_value") else secret
        return bool(value)

    # ---------------- 派生属性 ----------------

    @property
    def db_pool_limit(self) -> int:
        """当前 workload 允许的最大池大小（`24` §15.1）。"""
        return DB_POOL_BY_WORKLOAD[self.workload]

    @property
    def db_url(self) -> str:
        """SQLAlchemy 异步 URL（asyncmy 驱动）。**含口令，禁止打日志**。"""
        pwd = self.db_password.get_secret_value()
        url = (
            f"mysql+asyncmy://{self.db_user}:{pwd}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
            f"?charset=utf8mb4"
        )
        # REQUIRE SSL 账号不带 ssl 参数会在认证阶段失败（表现成 Access denied，
        # 会被误判成口令错）。主机名校验恒 true：放宽只属于迁移侧隔离环境。
        if self.db_ssl_ca_file:
            url += f"&ssl_ca={quote(self.db_ssl_ca_file)}&ssl_check_hostname=true"
        return url

    @property
    def celery_broker_url(self) -> str:
        """Celery broker URL（指向 redis-work）。**含口令，禁止打日志**。"""
        pwd = self.redis_work_password.get_secret_value()
        return f"redis://:{pwd}@{self.redis_work_host}:{self.redis_work_port}/0"

    def safe_summary(self) -> dict[str, str | int | float]:
        """脱敏摘要，可安全写日志/健康检查。

        **只输出非敏感项**；口令、DSN、API Key 一律不出现。
        """
        return {
            "environment": self.environment.value,
            "release_id": self.release_id,
            "workload": self.workload.value,
            "owner": self.owner,
            "instance_id": self.instance_id,
            "db_host": f"{self.db_host}:{self.db_port}/{self.db_name}",
            "db_user": self.db_user,
            "db_pool_size": self.db_pool_size,
            "redis_cache": f"{self.redis_cache_host}:{self.redis_cache_port}",
            "redis_work": f"{self.redis_work_host}:{self.redis_work_port}",
            "celery_keyprefix": self.celery_global_keyprefix,
            "nacos": f"{self.nacos_server}/{self.nacos_namespace}/{self.nacos_data_id}",
            "log_level": self.log_level,
        }


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """进程内单例。启动时调用一次，缺失必填项会立即抛 ``ValidationError``。

    生产（``SPARKRISE_ENVIRONMENT=production``）**不接受 ENV 里的凭据**：
    改由 ``common/config/bootstrap.py`` 从只读 Secret 挂载装配，缺失即抛。
    这是本模块唯一读 ``os.environ`` 的地方——只为在造 Settings 之前
    先判断走哪条装载路径（Settings 的必填字段让「先造再用」不可能）。
    """
    if (
        os.environ.get("SPARKRISE_ENVIRONMENT", "").strip().lower()
        == Environment.PRODUCTION.value
    ):
        from sparkrise.common.config.bootstrap import production_settings

        return production_settings()
    return Settings()  # type: ignore[call-arg]
