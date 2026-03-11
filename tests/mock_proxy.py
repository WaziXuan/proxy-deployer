"""
mock_proxy.py - 最小化 HTTP CONNECT 代理服务器
用于本地集成测试，模拟住宅 HTTP 代理出口

用法：
  python3 tests/mock_proxy.py --port 12321

特性：
  - 接受 HTTP CONNECT 请求（gost 转发流量用）
  - 忽略 Proxy-Authorization（测试用，不校验凭据）
  - 将连接桥接到实际目标（可选：--blackhole 模式只接受不转发）
  - 记录所有连接请求到控制台
"""

import argparse
import base64
import re
import select
import socket
import sys
import threading
import time
from datetime import datetime


def log(msg):
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] [proxy] {msg}", flush=True)


def bridge(src, dst, label=""):
    """双向转发两个 socket 的数据"""
    try:
        while True:
            r, _, _ = select.select([src, dst], [], [], 30)
            if not r:
                break
            for sock in r:
                other = dst if sock is src else src
                try:
                    data = sock.recv(65536)
                    if not data:
                        return
                    other.sendall(data)
                except OSError:
                    return
    finally:
        try:
            src.close()
        except OSError:
            pass
        try:
            dst.close()
        except OSError:
            pass


def handle_client(client_sock, addr, blackhole=False):
    try:
        # 读取 HTTP 请求头
        raw = b""
        while b"\r\n\r\n" not in raw:
            chunk = client_sock.recv(4096)
            if not chunk:
                return
            raw += chunk

        header_text = raw.decode(errors="replace")
        first_line  = header_text.split("\r\n")[0]

        # 解析 CONNECT host:port
        m = re.match(r"CONNECT\s+([^:]+):(\d+)\s+HTTP", first_line, re.IGNORECASE)
        if not m:
            log(f"  {addr} → 非 CONNECT 请求，拒绝")
            client_sock.send(b"HTTP/1.1 405 Method Not Allowed\r\n\r\n")
            return

        target_host = m.group(1)
        target_port = int(m.group(2))
        log(f"  {addr} → CONNECT {target_host}:{target_port}")

        if blackhole:
            # 黑洞模式：接受连接但不转发，用于测试连接建立
            client_sock.send(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            log(f"  {addr} → [blackhole] 连接已接受，丢弃所有数据")
            # 等待客户端关闭
            try:
                client_sock.settimeout(5)
                while client_sock.recv(4096):
                    pass
            except (OSError, socket.timeout):
                pass
            return

        # 正常模式：连接目标并桥接
        try:
            target_sock = socket.create_connection((target_host, target_port), timeout=10)
        except OSError as e:
            log(f"  {addr} → 连接 {target_host}:{target_port} 失败: {e}")
            client_sock.send(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            return

        client_sock.send(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        log(f"  {addr} → 桥接建立，开始转发")
        bridge(client_sock, target_sock)
        log(f"  {addr} → 连接关闭")

    except Exception as e:
        log(f"  {addr} → 处理异常: {e}")
    finally:
        try:
            client_sock.close()
        except OSError:
            pass


def run_proxy(host="0.0.0.0", port=12321, blackhole=False):
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind((host, port))
    server.listen(100)

    mode = "blackhole" if blackhole else "bridge"
    log(f"Mock HTTP CONNECT proxy 启动 [{mode}模式]")
    log(f"监听地址: {host}:{port}")
    log("等待连接... (Ctrl+C 停止)")

    try:
        while True:
            client, addr = server.accept()
            t = threading.Thread(
                target=handle_client,
                args=(client, addr, blackhole),
                daemon=True,
            )
            t.start()
    except KeyboardInterrupt:
        log("代理服务器已停止")
    finally:
        server.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Mock HTTP CONNECT Proxy")
    parser.add_argument("--host",      default="0.0.0.0")
    parser.add_argument("--port",      type=int, default=12321)
    parser.add_argument("--blackhole", action="store_true",
                        help="接受连接但不转发（用于快速测试连接建立）")
    args = parser.parse_args()
    run_proxy(args.host, args.port, args.blackhole)
