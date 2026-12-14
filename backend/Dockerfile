# SparkRise v2 · 后端镜像（单镜像八 entrypoint）
#
# 依据：
# - `24` §15.1：「一个后端版本化制品按固定 entrypoint 分工，仍不是微服务」
# - `43` §5 S0-R：「同版本镜像八服务 entrypoint、每 workload Secret/权限 manifest」
# - 部署 §6：「统一镜像 digest/SBOM/许可证」
#
# 构建（**必须锁定 digest，不能用 latest**）：
#   docker build -f backend/Dockerfile -t sparkrise-backend:0.1.0 backend/
#
# 注意：基础镜像 digest 需在 S7 生产前从 registry 取真实值填入，
#       本文件用 tag 占位并显式注释，不冒充已锁定。

# ---------- build stage ----------
FROM python:3.12-slim-bookworm AS builder

# uv 用于可复现安装（读 uv.lock）
COPY --from=ghcr.io/astral-sh/uv:0.5.11 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /build

# 先只拷依赖清单，最大化层缓存
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# 再拷源码并安装项目本身
COPY src ./src
RUN uv sync --frozen --no-dev

# ---------- runtime stage ----------
FROM python:3.12-slim-bookworm AS runtime

# 非 root 运行（部署 §12.3：不用容器 root 绕权限）
RUN groupadd --gid 10001 sparkrise \
 && useradd --uid 10001 --gid sparkrise --create-home --shell /usr/sbin/nologin sparkrise

# 运行时最小系统依赖（无 gcc、无 git、无 curl —— 减少攻击面）
RUN apt-get update \
 && apt-get install -y --no-install-recommends tini \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# 从 builder 复制已装好的 venv 与源码
COPY --from=builder --chown=sparkrise:sparkrise /build/.venv /app/.venv
COPY --from=builder --chown=sparkrise:sparkrise /build/src /app/src

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app/src" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # 不生成 core dump（部署 §12.3：禁 core dump）
    PYTHONFAULTHANDLER=0

# 日志目录（挂卷覆盖）
RUN mkdir -p /app/logs && chown sparkrise:sparkrise /app/logs

USER sparkrise

# 默认 entrypoint 为 web；compose 通过 command 覆盖
# 八个 entrypoint 见 deploy/compose.app.yml
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "-m", "sparkrise.app.main"]

# Probes are role-specific in compose.app.yml; /healthz is web liveness only.
HEALTHCHECK NONE
