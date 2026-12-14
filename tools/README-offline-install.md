# 本地离线安装依赖

## 背景

本地网络对 PyPI 官方源与全部国内镜像都超时或 403（`aiohttp`/`grpcio`/`mako` 等包下载失败）。
服务器（47.117.60.42）访问阿里云镜像正常，因此采用**服务器下载 wheel → 传回本地 → 离线安装**。

## 为什么会有 `.wheels/` 目录

`backend/uv.lock` 锁定的 57 个包，其 Windows/cp312 wheel 已一次性下载并缓存在仓库根
`.wheels/`（34MB，已在 `.gitignore`）。本地装环境时**不需要联网**。

## 一次性恢复本地环境

```bash
cd backend

# 1. 建 venv（Python 3.12）
uv venv --python 3.12

# 2. 导出运行依赖列表
uv export --frozen --no-hashes --format requirements-txt -o /tmp/req.txt
grep -viE "^-e|sparkrise|uvloop|httptools" /tmp/req.txt > /tmp/req2.txt
#   uvloop/httptools 是 uvicorn[standard] 的 Linux 专用包，Windows 不需要

# 3. 离线安装
uv pip install --python .venv --no-index --find-links ../.wheels --offline -r /tmp/req2.txt

# 4. 装测试依赖
uv pip install --python .venv --no-index --find-links ../.wheels --offline pytest pytest-asyncio

# 5. 验证
.venv/Scripts/python.exe -c "import fastapi,celery,sqlalchemy,pydantic; print('OK')"
```

## 跑测试

```bash
cd backend
env SPARKRISE_RELEASE_ID=local-test \
    SPARKRISE_DB_USER=u SPARKRISE_DB_PASSWORD=p \
    SPARKRISE_REDIS_CACHE_PASSWORD=c SPARKRISE_REDIS_WORK_PASSWORD=w \
    PYTHONPATH=src \
    .venv/Scripts/python.exe -m pytest tests
```

预期：`104 passed`

## 起本地 web

```bash
cd backend
env SPARKRISE_RELEASE_ID=dev-local-0001 \
    SPARKRISE_DB_USER=sr_web SPARKRISE_DB_PASSWORD=<真实口令> \
    SPARKRISE_REDIS_CACHE_PASSWORD=<真实口令> \
    SPARKRISE_REDIS_WORK_PASSWORD=<真实口令> \
    PYTHONPATH=src \
    .venv/Scripts/python.exe -m sparkrise.app.main
# 访问 http://127.0.0.1:8000/healthz
```

## 连远程中间件

中间件只绑定 `127.0.0.1`，需先建 SSH 隧道：

```bash
./tools/dev-tunnel.sh          # 前台
./tools/dev-tunnel.sh --check  # 检查连通
./tools/dev-tunnel.sh --stop   # 停止
```

之后 `.env` 里用 `127.0.0.1:3306` / `6390` / `6391` / `8848` / `6333` / `9000`。

## 重新下载 wheel（依赖变更后）

```bash
# 在服务器上
cd /tmp/lockwork
export PATH=$HOME/.local/bin:$PATH
uv export --frozen --no-hashes --format requirements-txt -o /tmp/req4.txt
grep -viE '^(uvloop|httptools)==' /tmp/req4.txt > /tmp/req5.txt
rm -rf /tmp/ww && mkdir -p /tmp/ww
python3 -m pip download -d /tmp/ww --no-deps \
  --platform win_amd64 --python-version 312 --implementation cp --abi cp312 \
  --only-binary=:all: -i https://mirrors.aliyun.com/pypi/simple -r /tmp/req5.txt
tar czf /tmp/wheels.tar.gz -C /tmp/ww .

# 本地
scp root@47.117.60.42:/tmp/wheels.tar.gz .wheels/
cd .wheels && tar xzf wheels.tar.gz
```

## 注意事项

- **`.wheels/` 不入库**：34MB 二进制，且可由上述流程重建
- **wheel 平台绑定**：当前是 `win_amd64` + `cp312`，换 Python 小版本或换平台需重新下载
- **服务器装依赖可用阿里云镜像**：`pip3 install --break-system-packages -i https://mirrors.aliyun.com/pypi/simple <pkg>`
- **不要把镜像地址写进 `uv.lock`**：`uv lock` 会把 index URL 固化到锁文件，导致后续换源失效（WL-118 踩过的坑）
