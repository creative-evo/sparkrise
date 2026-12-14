"""用 paramiko 建 SSH 本地端口转发隧道（Windows 下无需 ssh 客户端/密钥）。

## 为什么需要这个脚本

`tools/dev-tunnel.sh` 走系统 `ssh` + 密钥认证，在本机被拒
（`Permission denied (publickey,password)`）。而 `07-工作日志.md:2452` 记录过
「已验证 paramiko 转发可用」——paramiko 走密码认证，是另一条路。

本项目**不把服务器口令写进仓库**（`07-工作日志.md:1499`、`47:389` 都有清零验证），
所以口令从环境变量读，不落在任何文件里：

    SR_SSH_PASSWORD=xxx python tools/paramiko_tunnel.py

## 映射（与 dev-tunnel.sh 保持一致）

    3306 MySQL / 6390 redis-cache / 6391 redis-work / 8848 Nacos
    6333 Qdrant / 9000 MinIO S3 / 9001 MinIO Console
    9100 sparkrise-minio S3 / 9101 sparkrise-minio Console（远程避开 9000/9001 冲突）

## 用法

    python tools/paramiko_tunnel.py            # 前台运行，Ctrl-C 断开
    python tools/paramiko_tunnel.py --check    # 只测连通，不建隧道

只转发你指定的端口，避免一次开 7 条（E2E 只需要 MySQL）：
    SR_TUNNEL_PORTS=3306 python tools/paramiko_tunnel.py

本地端口被别的进程占用时（Windows 上很常见），支持显式写成 ``本地:远端``：
    SR_TUNNEL_PORTS=19100:9100 python tools/paramiko_tunnel.py
"""

from __future__ import annotations

import os
import select
import socket
import sys
import threading
import time

import paramiko

SSH_HOST = os.environ.get("SR_SSH_HOST", "47.117.60.42")
SSH_PORT = int(os.environ.get("SR_SSH_PORT", "22"))
SSH_USER = os.environ.get("SR_SSH_USER", "root")

#: 本地端口 → 远端端口。默认只开 MySQL（E2E 用不到其余），
#: 要全开用 SR_TUNNEL_PORTS=3306,6390,6391,8848,6333,9000,9001
DEFAULT_PORTS = "3306"
PORT_MAP = {
    3306: 3306,
    6390: 6390,
    6391: 6391,
    8848: 8848,
    6333: 6333,
    9000: 9000,
    9001: 9001,
    # sparkrise-minio 容器：远程 9100=API / 9101=Console（避开远程 sr-minio 占用的 9000/9001）
    9100: 9100,
    9101: 9101,
}


def _password() -> str:
    pwd = os.environ.get("SR_SSH_PASSWORD", "")
    if not pwd:
        sys.exit(
            "缺少 SR_SSH_PASSWORD。本脚本刻意不读仓库里的口令（会被清零）。\n"
            "用法：SR_SSH_PASSWORD=<口令> python tools/paramiko_tunnel.py"
        )
    return pwd


def _parse_ports(raw: str) -> list[tuple[int, int]]:
    """解析 ``SR_TUNNEL_PORTS``：可写 ``3306``（本地=远端）或 ``19100:9100``。"""
    pairs: list[tuple[int, int]] = []
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok:
            continue
        if ":" in tok:
            local_s, remote_s = tok.split(":", 1)
            pairs.append((int(local_s), int(remote_s)))
        else:
            port = int(tok)
            pairs.append((port, PORT_MAP[port]))
    return pairs


def _forward(local_port: int, remote_port: int, transport: paramiko.Transport) -> None:
    """单条本地转发：本地 listen → channel → 远端。"""
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", local_port))
    server.listen(16)
    print(f"[tunnel] 127.0.0.1:{local_port} → 远端 {remote_port}", flush=True)

    while True:
        client, _ = server.accept()
        try:
            chan = transport.open_channel(
                "direct-tcpip", ("127.0.0.1", remote_port), client.getpeername()
            )
        except Exception as exc:  # noqa: BLE001 —— 单连接失败不应终止整条隧道
            print(f"[tunnel] {local_port} 打开通道失败：{exc}", flush=True)
            client.close()
            continue

        def _pump(src, dst):
            try:
                while True:
                    r, _, _ = select.select([src], [], [], 1.0)
                    if not r:
                        continue
                    data = src.recv(4096)
                    if not data:
                        break
                    dst.sendall(data)
            except Exception:  # noqa: BLE001
                pass
            finally:
                try:
                    dst.close()
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=_pump, args=(client, chan), daemon=True).start()
        threading.Thread(target=_pump, args=(chan, client), daemon=True).start()


def main() -> None:
    pairs = _parse_ports(os.environ.get("SR_TUNNEL_PORTS", DEFAULT_PORTS))
    check_only = "--check" in sys.argv

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    print(f"[tunnel] 连接 {SSH_USER}@{SSH_HOST}:{SSH_PORT} …", flush=True)
    client.connect(
        SSH_HOST,
        port=SSH_PORT,
        username=SSH_USER,
        password=_password(),
        timeout=15,
        allow_agent=False,
        look_for_keys=False,
    )
    print("[tunnel] SSH 认证成功", flush=True)
    transport = client.get_transport()
    assert transport is not None

    if check_only:
        for local_port, remote_port in pairs:
            try:
                transport.open_channel(
                    "direct-tcpip", ("127.0.0.1", remote_port), ("127.0.0.1", 0)
                ).close()
                print(f"[check] 远端 {remote_port}（本地 {local_port}）✅ 可达", flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[check] 远端 {remote_port}（本地 {local_port}）❌ {exc}", flush=True)
        client.close()
        return

    for local_port, remote_port in pairs:
        threading.Thread(
            target=_forward, args=(local_port, remote_port, transport), daemon=True
        ).start()

    print("[tunnel] 隧道就绪，Ctrl-C 结束", flush=True)
    try:
        while transport.is_active():
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        client.close()
        print("[tunnel] 已关闭", flush=True)


if __name__ == "__main__":
    main()
