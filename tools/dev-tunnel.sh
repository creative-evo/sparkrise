#!/usr/bin/env bash
# SparkRise v2 · 本地开发 SSH 隧道
#
# 用途：把服务器上的中间件（仅绑定 127.0.0.1）通过 SSH 隧道映射到本地，
#       让本地开发环境可以连真实 MySQL / Redis / Nacos / Qdrant / MinIO。
#
# 依据：AGENTS.md「依赖中间件可访问远程云服务」+ 部署 §3「中间件不暴露公网」
#
# 为什么必须用隧道而不是开放端口：
#   服务器上所有中间件只绑定 127.0.0.1（docker -p 127.0.0.1:xxxx:xxxx），
#   这是部署文档要求的安全姿态。直接改成 0.0.0.0 会让 MySQL/Redis 面对公网扫描。
#   SSH 隧道既加密又不改变服务器安全边界。
#
# 用法：
#   ./tools/dev-tunnel.sh              # 前台运行（Ctrl-C 断开）
#   ./tools/dev-tunnel.sh --check      # 只检查连通性，不建隧道
#   ./tools/dev-tunnel.sh --status     # 看隧道是否在跑
#
# 前置：本地需有 ssh 客户端；服务器 SSH 可达（默认 22 端口）
#
# 端口映射表：
#   本地 3306 → 服务器 MySQL 8.4（业务库 sparkrise）
#   本地 6390 → 服务器 redis-cache（会话/CSRF/限流）
#   本地 6391 → 服务器 redis-work（Celery 队列）
#   本地 8848 → 服务器 Nacos（仅配置中心）
#   本地 6333 → 服务器 Qdrant（向量库）
#   本地 9000 → 服务器 MinIO（对象存储）
#   本地 9001 → 服务器 MinIO Console

set -uo pipefail

# ---------- 配置（可用环境变量覆盖）----------
SR_SSH_HOST="${SR_SSH_HOST:-47.117.60.42}"
SR_SSH_USER="${SR_SSH_USER:-root}"
SR_SSH_PORT="${SR_SSH_PORT:-22}"

# 本地端口 → 服务器端口。键是本地端口，值是服务器上的目标端口。
# 改这里就能改映射；本地端口若被占用，脚本会先检测并报错。
declare -A TUNNELS=(
  [3306]=3306   # MySQL
  [6390]=6390   # redis-cache
  [6391]=6391   # redis-work
  [8848]=8848   # Nacos
  [6333]=6333   # Qdrant HTTP
  [9000]=9000   # MinIO S3
  [9001]=9001   # MinIO Console
)

PID_FILE="$HOME/.sparkrise-tunnel.pid"
LOG_FILE="$HOME/.sparkrise-tunnel.log"

# ---------- 工具函数 ----------
log() { printf '[%s] %s\n' "$(date '+%H:%M:%S')" "$*"; }
die() { log "ERROR: $*"; exit 1; }

need_ssh() {
  command -v ssh >/dev/null 2>&1 || die "本地未找到 ssh 客户端"
}

# 检查本地端口是否已被占用（排除我们自己）
port_busy() {
  local p="$1"
  # Windows Git Bash 没有 ss/lsof 时的兜底：用 bash 的 /dev/tcp
  if timeout 1 bash -c "</dev/tcp/127.0.0.1/$p" 2>/dev/null; then
    return 0
  fi
  return 1
}

# ---------- 子命令：--status ----------
cmd_status() {
  if [[ -f "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    log "隧道运行中，PID=$(cat "$PID_FILE")"
    log "日志：$LOG_FILE"
    return 0
  fi
  log "隧道未运行"
  return 1
}

# ---------- 子命令：--check ----------
cmd_check() {
  log "检查本地映射端口连通性（需先启动隧道）"
  local ok=0 fail=0
  for local_p in "${!TUNNELS[@]}"; do
    if timeout 2 bash -c "</dev/tcp/127.0.0.1/$local_p" 2>/dev/null; then
      printf '  ✅ 127.0.0.1:%-5s → 远程 %s\n' "$local_p" "${TUNNELS[$local_p]}"
      ok=$((ok+1))
    else
      printf '  ❌ 127.0.0.1:%-5s 不通\n' "$local_p"
      fail=$((fail+1))
    fi
  done
  log "结果：$ok 通 / $fail 不通"
  [[ $fail -eq 0 ]] || return 1
}

# ---------- 主流程 ----------
cmd_start() {
  need_ssh

  # 已在跑就不重复启
  if [[ -f "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; then
    log "隧道已在运行（PID=$(cat "$PID_FILE")），如需重启先 --stop"
    return 0
  fi

  # 端口占用预检：本地端口若被别的进程占了，SSH 会静默失败
  local busy=()
  for local_p in "${!TUNNELS[@]}"; do
    port_busy "$local_p" && busy+=("$local_p")
  done
  if [[ ${#busy[@]} -gt 0 ]]; then
    log "以下本地端口已被占用，隧道无法绑定：${busy[*]}"
    log "请先停掉占用进程，或改 TUNNELS 里的本地端口"
    return 1
  fi

  # 拼 -L 参数
  local -a L_ARGS=()
  for local_p in "${!TUNNELS[@]}"; do
    L_ARGS+=(-L "${local_p}:127.0.0.1:${TUNNELS[$local_p]}")
  done

  log "建立隧道 → ${SR_SSH_USER}@${SR_SSH_HOST}:${SR_SSH_PORT}"
  log "映射：${!TUNNELS[*]}"

  # ExitOnForwardFailure：端口绑定失败立即退出，不静默吞掉
  # ServerAliveInterval：保活，避免云厂商 NAT 超时断链
  ssh -N \
      -o ExitOnForwardFailure=yes \
      -o ServerAliveInterval=30 \
      -o ServerAliveCountMax=3 \
      -o StrictHostKeyChecking=accept-new \
      -p "$SR_SSH_PORT" \
      "${L_ARGS[@]}" \
      "${SR_SSH_USER}@${SR_SSH_HOST}" \
      >> "$LOG_FILE" 2>&1 &

  local pid=$!
  echo "$pid" > "$PID_FILE"
  sleep 2

  if kill -0 "$pid" 2>/dev/null; then
    log "隧道已启动（PID=$pid）"
    log "现在可以用 127.0.0.1:3306 / 6390 / 6391 / 8848 / 6333 / 9000 访问远程中间件"
    log "断开：./tools/dev-tunnel.sh --stop"
    return 0
  fi

  log "隧道启动失败，见日志：$LOG_FILE"
  tail -5 "$LOG_FILE" 2>/dev/null
  rm -f "$PID_FILE"
  return 1
}

cmd_stop() {
  if [[ ! -f "$PID_FILE" ]]; then
    log "没有记录在案的隧道进程"
    return 0
  fi
  local pid
  pid=$(cat "$PID_FILE")
  if kill -0 "$pid" 2>/dev/null; then
    kill "$pid" 2>/dev/null
    log "已停止隧道（PID=$pid）"
  else
    log "PID $pid 已不存在"
  fi
  rm -f "$PID_FILE"
}

case "${1:-start}" in
  --check)  cmd_check ;;
  --status) cmd_status ;;
  --stop)   cmd_stop ;;
  start)    cmd_start ;;
  *)        echo "用法: $0 [start|--stop|--check|--status]"; exit 1 ;;
esac
