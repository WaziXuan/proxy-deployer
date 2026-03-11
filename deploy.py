#!/usr/bin/env python3
"""
VPS Proxy Auto-Deployer
=======================
自动化完成：VPS初始化 → gost部署 → 住宅代理转发 → Clash订阅生成 → 本地验证

依赖安装：
  python3 -m pip install paramiko pyyaml requests

用法：
  python3 deploy.py                    # 按 config.yaml 执行全部步骤
  python3 deploy.py --step verify      # 只执行验证步骤
  python3 deploy.py --dry-run          # 打印计划，不实际执行
"""

import argparse
import os
import re
import secrets
import string
import subprocess
import sys
import time
from pathlib import Path

import paramiko
import requests
import yaml

# ─────────────────────────── 颜色输出 ────────────────────────────

class C:
    RESET  = "\033[0m"
    BOLD   = "\033[1m"
    RED    = "\033[91m"
    GREEN  = "\033[92m"
    YELLOW = "\033[93m"
    BLUE   = "\033[94m"
    CYAN   = "\033[96m"

def info(msg):    print(f"{C.CYAN}[INFO]{C.RESET}  {msg}")
def ok(msg):      print(f"{C.GREEN}[OK]{C.RESET}    {msg}")
def warn(msg):    print(f"{C.YELLOW}[WARN]{C.RESET}  {msg}")
def error(msg):   print(f"{C.RED}[ERROR]{C.RESET} {msg}")
def step(msg):    print(f"\n{C.BOLD}{C.BLUE}══ {msg} ══{C.RESET}")
def sub(msg):     print(f"  {C.YELLOW}→{C.RESET} {msg}")

# ─────────────────────────── 辅助工具 ────────────────────────────

GOST_VERSION = "3.0.0"
GOST_DOWNLOAD_URL = (
    "https://github.com/go-gost/gost/releases/download/"
    "v{ver}/gost_{ver}_linux_amd64.tar.gz"
).format(ver=GOST_VERSION)


def random_password(length=24):
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def load_config(path="config.yaml"):
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)

    # 解析密码：auto → 随机生成
    svc = cfg["proxy_service"]
    if svc.get("ss_password", "auto") == "auto":
        svc["ss_password"] = random_password()
        info(f"生成住宅节点 SS 密码: {svc['ss_password']}")
    if svc.get("ss_direct_password", "auto") == "auto":
        svc["ss_direct_password"] = random_password()
        info(f"生成直连节点 SS 密码: {svc['ss_direct_password']}")

    # 展开 ~ 路径
    cfg["vps"]["ssh_key"] = os.path.expanduser(cfg["vps"]["ssh_key"])

    return cfg


def read_pubkey(privkey_path):
    """读取与私钥配对的公钥内容"""
    pub_path = privkey_path + ".pub"
    if not os.path.exists(pub_path):
        raise FileNotFoundError(f"公钥文件不存在: {pub_path}")
    with open(pub_path) as f:
        return f.read().strip()

# ─────────────────────────── SSH 连接 ────────────────────────────

class SSHClient:
    def __init__(self, cfg, use_root=True, dry_run=False):
        self.cfg = cfg
        self.dry_run = dry_run
        self.client = None

        vps = cfg["vps"]
        if use_root:
            self.host = vps["ip"]
            self.port = vps["ssh_port"]
            self.user = vps["ssh_user"]
        else:
            self.host = vps["ip"]
            self.port = vps["ssh_port"]
            self.user = cfg["proxy_user"]["username"]

        self.key_path = vps["ssh_key"]
        self.password = vps.get("ssh_password") or None

    def connect(self):
        if self.dry_run:
            info(f"[dry-run] SSH 连接 {self.user}@{self.host}:{self.port}")
            return
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        connect_kwargs = dict(
            hostname=self.host,
            port=self.port,
            username=self.user,
            timeout=15,
        )
        if os.path.exists(self.key_path):
            connect_kwargs["key_filename"] = self.key_path
        if self.password:
            connect_kwargs["password"] = self.password
        if not connect_kwargs.get("key_filename") and not connect_kwargs.get("password"):
            raise RuntimeError("无可用的SSH认证方式（密钥文件不存在且未提供密码）")

        self.client.connect(**connect_kwargs)
        ok(f"SSH 已连接: {self.user}@{self.host}:{self.port}")

    def run(self, cmd, check=True, timeout=60, desc=None):
        """执行远程命令，返回 (stdout, stderr, exit_code)"""
        if desc:
            sub(desc)
        if self.dry_run:
            print(f"    $ {cmd}")
            return "", "", 0

        _, stdout, stderr = self.client.exec_command(cmd, timeout=timeout)
        exit_code = stdout.channel.recv_exit_status()
        out = stdout.read().decode(errors="replace").strip()
        err = stderr.read().decode(errors="replace").strip()

        if check and exit_code != 0:
            error(f"命令失败 (exit {exit_code}): {cmd}")
            if err:
                print(f"    stderr: {err}")
            raise RuntimeError(f"Remote command failed: {cmd}")
        return out, err, exit_code

    def put_text(self, remote_path, content, desc=None):
        """上传字符串内容到远端文件"""
        if desc:
            sub(desc)
        if self.dry_run:
            print(f"    PUT {remote_path} ({len(content)} bytes)")
            return
        sftp = self.client.open_sftp()
        with sftp.file(remote_path, "w") as f:
            f.write(content)
        sftp.close()

    def close(self):
        if self.client:
            self.client.close()

# ─────────────────────────── Phase 1: 系统初始化 ─────────────────

def phase_init_system(ssh: SSHClient, cfg: dict):
    step("Phase 1 · 系统初始化")
    vps = cfg["vps"]
    pu  = cfg["proxy_user"]

    # 检测发行版
    out, _, _ = ssh.run("cat /etc/os-release | grep ^ID=", desc="检测系统发行版")
    distro = out.lower()
    if "debian" in distro or "ubuntu" in distro:
        pkg_cmd = "apt-get"
        install_cmd = "apt-get install -y -q"
        update_cmd  = "apt-get update -q"
    elif "centos" in distro or "rhel" in distro or "fedora" in distro:
        pkg_cmd = "yum"
        install_cmd = "yum install -y -q"
        update_cmd  = "yum update -y -q"
    else:
        warn(f"未识别的发行版 ({distro})，默认使用 apt-get")
        pkg_cmd = "apt-get"
        install_cmd = "apt-get install -y -q"
        update_cmd  = "apt-get update -q"

    # 更新并安装基础依赖
    ssh.run(update_cmd, timeout=120, desc="更新软件包列表")
    ssh.run(f"{install_cmd} curl wget tar gzip ufw unzip ca-certificates", timeout=120,
            desc="安装基础依赖")

    # 创建 proxyuser（若不存在）
    out, _, rc = ssh.run(f"id {pu['username']}", check=False)
    if rc != 0:
        ssh.run(f"useradd -m -s /bin/bash {pu['username']}", desc=f"创建用户 {pu['username']}")
        ok(f"用户 {pu['username']} 已创建")
    else:
        info(f"用户 {pu['username']} 已存在，跳过创建")

    # 部署公钥
    try:
        pubkey = read_pubkey(vps["ssh_key"])
        home_dir = f"/home/{pu['username']}"
        ssh.run(f"mkdir -p {home_dir}/.ssh && chmod 700 {home_dir}/.ssh",
                desc="创建 .ssh 目录")
        ssh.put_text(f"{home_dir}/.ssh/authorized_keys", pubkey + "\n",
                     desc="上传公钥")
        ssh.run(f"chmod 600 {home_dir}/.ssh/authorized_keys && "
                f"chown -R {pu['username']}:{pu['username']} {home_dir}/.ssh",
                desc="设置公钥权限")
        ok("SSH 公钥已部署")
    except FileNotFoundError as e:
        warn(str(e) + "，跳过公钥部署")

    # sysctl 网络优化（含 BBR）
    sysctl_conf = """# VPS Proxy Optimizer
net.core.rmem_max = 67108864
net.core.wmem_max = 67108864
net.ipv4.tcp_rmem = 4096 87380 67108864
net.ipv4.tcp_wmem = 4096 65536 67108864
net.core.netdev_max_backlog = 250000
net.ipv4.tcp_fastopen = 3
net.ipv4.tcp_mtu_probing = 1
net.core.somaxconn = 65535
net.ipv4.tcp_max_syn_backlog = 65535
net.core.default_qdisc = fq
net.ipv4.tcp_congestion_control = bbr
"""
    ssh.put_text("/etc/sysctl.d/99-proxy-opt.conf", sysctl_conf,
                 desc="写入 sysctl 优化配置")
    ssh.run("sysctl -p /etc/sysctl.d/99-proxy-opt.conf", check=False,
            desc="应用 sysctl 参数")
    ok("系统初始化完成")


# ─────────────────────────── Phase 2: 防火墙 ─────────────────────

def phase_setup_firewall(ssh: SSHClient, cfg: dict):
    step("Phase 2 · 防火墙配置")
    svc = cfg["proxy_service"]
    ports = [
        cfg["vps"]["ssh_port"],
        svc["ss_port"],
        svc["ss_direct_port"],
        svc["sub_port"],
    ]

    # 重置并配置 ufw
    ssh.run("ufw --force reset", desc="重置 ufw 规则")
    ssh.run("ufw default deny incoming", desc="默认拒绝入站")
    ssh.run("ufw default allow outgoing", desc="默认允许出站")
    for p in ports:
        ssh.run(f"ufw allow {p}/tcp", desc=f"放行 TCP {p}")
    # SS 同时放行 UDP（可选）
    ssh.run(f"ufw allow {svc['ss_port']}/udp", desc=f"放行 UDP {svc['ss_port']}")
    ssh.run("ufw --force enable", desc="启用 ufw")

    out, _, _ = ssh.run("ufw status numbered", desc="检查防火墙状态")
    info(f"防火墙规则:\n{out}")
    ok("防火墙配置完成")


# ─────────────────────────── Phase 3: 部署 gost ──────────────────

GOST_BINARY = "/usr/local/bin/gost"

def phase_deploy_gost(ssh: SSHClient, cfg: dict):
    step("Phase 3 · 部署 gost")

    # 检查是否已安装且版本匹配
    out, _, rc = ssh.run(f"{GOST_BINARY} -V 2>&1 || true", check=False)
    if rc == 0 and GOST_VERSION in out:
        ok(f"gost {GOST_VERSION} 已存在，跳过下载")
        return

    # 下载并安装
    tmp = f"/tmp/gost_{GOST_VERSION}.tar.gz"
    ssh.run(
        f"wget -q -O {tmp} '{GOST_DOWNLOAD_URL}'",
        timeout=120,
        desc=f"下载 gost v{GOST_VERSION}",
    )
    ssh.run(
        f"tar -xzf {tmp} -C /tmp && "
        f"mv /tmp/gost {GOST_BINARY} && "
        f"chmod +x {GOST_BINARY} && "
        f"rm -f {tmp}",
        desc="解压并安装 gost",
    )

    # 验证
    out, _, _ = ssh.run(f"{GOST_BINARY} -V 2>&1", desc="验证 gost 版本")
    ok(f"gost 安装成功: {out.strip()}")


# ─────────────────────────── Phase 4: 部署服务 ───────────────────

SERVICE_RES    = "gost-residential"
SERVICE_DIRECT = "gost-direct"


def build_gost_cmd(cfg: dict) -> str:
    """住宅节点：SS监听 → HTTP代理出口"""
    svc = cfg["proxy_service"]
    rp  = cfg["residential_proxy"]
    listen  = f"ss://{svc['ss_cipher']}:{svc['ss_password']}@:{svc['ss_port']}"
    forward = f"{rp['protocol']}://{rp['username']}:{rp['password']}@{rp['host']}:{rp['port']}"
    return f"{GOST_BINARY} -L '{listen}' -F '{forward}'"


def build_gost_direct_cmd(cfg: dict) -> str:
    """直连节点：SS监听，直接出站"""
    svc = cfg["proxy_service"]
    listen = f"ss://{svc['ss_cipher']}:{svc['ss_direct_password']}@:{svc['ss_direct_port']}"
    return f"{GOST_BINARY} -L '{listen}'"


def build_systemd_unit(cmd: str, user: str, description: str) -> str:
    return f"""[Unit]
Description={description}
After=network.target

[Service]
Type=simple
User={user}
ExecStart={cmd}
Restart=always
RestartSec=5
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
"""


def _deploy_one_service(ssh: SSHClient, name: str, cmd: str, user: str, desc: str):
    unit_path = f"/etc/systemd/system/{name}.service"
    ssh.put_text(unit_path, build_systemd_unit(cmd, user, desc),
                 desc=f"写入 {name} unit 文件")
    ssh.run(f"systemctl enable {name}", desc=f"设置 {name} 开机自启")
    ssh.run(f"systemctl restart {name}", desc=f"启动 {name}")
    if not ssh.dry_run:
        time.sleep(2)
    out, _, _ = ssh.run(f"systemctl is-active {name}", check=False)
    if ssh.dry_run or out.strip() == "active":
        ok(f"{name} 运行正常")
    else:
        error(f"{name} 未正常启动，检查日志：")
        log, _, _ = ssh.run(f"journalctl -u {name} -n 30 --no-pager", check=False)
        print(log)
        raise RuntimeError(f"服务 {name} 启动失败")


def phase_deploy_service(ssh: SSHClient, cfg: dict):
    step("Phase 4 · 部署代理服务")
    pu = cfg["proxy_user"]
    ssh.run("systemctl daemon-reload", desc="重载 systemd")
    _deploy_one_service(ssh, SERVICE_RES,    build_gost_cmd(cfg),
                        pu["username"], "Gost Residential Proxy")
    _deploy_one_service(ssh, SERVICE_DIRECT, build_gost_direct_cmd(cfg),
                        pu["username"], "Gost Direct Proxy")


# ─────────────────────────── Phase 5: 生成订阅 ───────────────────

SUB_DIR  = "/opt/proxy-sub"
SUB_FILE = f"{SUB_DIR}/config.yaml"

def build_clash_config(cfg: dict) -> str:
    vps   = cfg["vps"]
    svc   = cfg["proxy_service"]
    local = cfg["local"]
    node_res    = "VPS-Residential"
    node_direct = "VPS-Direct"

    return f"""# Clash 订阅配置 - 自动生成
# Generated by proxy-deployer

mixed-port: {local['clash_mixed_port']}
allow-lan: false
mode: rule
log-level: info

external-controller: {local['clash_api_host']}:{local['clash_api_port']}
secret: "{local['clash_api_secret']}"

dns:
  enable: true
  ipv6: false
  listen: 0.0.0.0:1053
  enhanced-mode: fake-ip
  fake-ip-range: 198.18.0.1/16
  nameserver:
    - 8.8.8.8
    - 1.1.1.1
  fallback:
    - 8.8.4.4

proxies:
  - name: "{node_res}"
    type: ss
    server: {vps['ip']}
    port: {svc['ss_port']}
    cipher: {svc['ss_cipher']}
    password: "{svc['ss_password']}"
    udp: true

  - name: "{node_direct}"
    type: ss
    server: {vps['ip']}
    port: {svc['ss_direct_port']}
    cipher: {svc['ss_cipher']}
    password: "{svc['ss_direct_password']}"
    udp: true

proxy-groups:
  - name: "Proxy"
    type: select
    proxies:
      - "{node_res}"
      - "{node_direct}"
      - DIRECT

rules:
  - GEOIP,private,DIRECT,no-resolve
  - GEOIP,CN,DIRECT
  - MATCH,Proxy
"""


def phase_generate_sub(ssh: SSHClient, cfg: dict):
    step("Phase 5 · 生成订阅配置")
    content = build_clash_config(cfg)

    ssh.run(f"mkdir -p {SUB_DIR}", desc=f"创建目录 {SUB_DIR}")
    ssh.put_text(SUB_FILE, content, desc="写入 config.yaml")
    ok(f"订阅配置已写入 {SUB_FILE}")


# ─────────────────────────── Phase 6: 订阅HTTP服务 ───────────────

SUB_SERVICE = "proxy-sub-server"

def build_sub_server_unit(cfg: dict, user: str) -> str:
    svc = cfg["proxy_service"]
    return f"""[Unit]
Description=Proxy Subscription HTTP Server
After=network.target

[Service]
Type=simple
User={user}
WorkingDirectory={SUB_DIR}
ExecStart=/usr/bin/python3 -m http.server {svc['sub_port']}
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
"""


def phase_start_sub_server(ssh: SSHClient, cfg: dict):
    step("Phase 6 · 启动订阅分发服务")
    pu = cfg["proxy_user"]

    unit = build_sub_server_unit(cfg, pu["username"])
    path = f"/etc/systemd/system/{SUB_SERVICE}.service"

    ssh.put_text(path, unit, desc="写入 sub-server unit")
    ssh.run("systemctl daemon-reload")
    ssh.run(f"systemctl enable {SUB_SERVICE}", desc=f"设置 {SUB_SERVICE} 开机自启")
    ssh.run(f"systemctl restart {SUB_SERVICE}", desc=f"启动 {SUB_SERVICE}")

    if not ssh.dry_run:
        time.sleep(1)
    out, _, rc = ssh.run(f"systemctl is-active {SUB_SERVICE}", check=False)
    if ssh.dry_run or out.strip() == "active":
        sub_url = (
            f"http://{cfg['vps']['ip']}:{cfg['proxy_service']['sub_port']}/config.yaml"
        )
        ok(f"{SUB_SERVICE} 运行正常")
        ok(f"订阅地址: {sub_url}")
    else:
        error(f"{SUB_SERVICE} 未正常启动")
        log, _, _ = ssh.run(f"journalctl -u {SUB_SERVICE} -n 20 --no-pager", check=False)
        print(log)
        raise RuntimeError(f"服务 {SUB_SERVICE} 启动失败")


# ─────────────────────────── Phase 7: 本地验证 ───────────────────

def phase_verify_local(cfg: dict):
    step("Phase 7 · 本地验证出口IP")
    local = cfg["local"]
    proxy_url = f"socks5://127.0.0.1:{local['clash_mixed_port']}"

    # 测试代理是否可达
    test_url = "https://api.ipify.org?format=json"
    info(f"通过 Clash 混合端口 {local['clash_mixed_port']} 查询出口IP...")

    # 先确认订阅可下载
    vps = cfg["vps"]
    svc = cfg["proxy_service"]
    sub_url = f"http://{vps['ip']}:{svc['sub_port']}/config.yaml"
    try:
        r = requests.get(sub_url, timeout=10)
        if r.status_code == 200:
            ok(f"订阅文件可访问: {sub_url}")
        else:
            warn(f"订阅HTTP响应异常: {r.status_code}")
    except Exception as e:
        warn(f"订阅文件访问失败（VPS侧服务可能未完全启动）: {e}")

    # 通过本地 Clash 端口查询出口IP
    proxies = {"http": proxy_url, "https": proxy_url}
    try:
        r = requests.get(test_url, proxies=proxies, timeout=15)
        exit_ip = r.json().get("ip", "unknown")
        ok(f"出口IP: {exit_ip}")

        rp = cfg["residential_proxy"]
        info(f"住宅代理目标主机: {rp['host']}")

        # 如果知道预期出口IP，在这里对比
        # expected_ip = "xxx.xxx.xxx.xxx"
        # if exit_ip == expected_ip:
        #     ok("出口IP与预期一致 ✓")
        # else:
        #     warn(f"出口IP ({exit_ip}) 与预期不符，请检查代理链路")

    except Exception as e:
        warn(f"无法通过 Clash 端口连接（请确保 Clash 已导入订阅并运行）: {e}")
        info("手动验证命令：")
        print(f"  curl --proxy socks5://127.0.0.1:{local['clash_mixed_port']} "
              f"https://api.ipify.org")

    # 输出 curl 验证命令供用户手动执行
    print(f"\n  {C.YELLOW}手动验证命令（PowerShell / Git Bash）:{C.RESET}")
    print(f"  curl --proxy socks5://127.0.0.1:{local['clash_mixed_port']} "
          f"https://api.ipify.org?format=json")
    print(f"  curl --proxy socks5://127.0.0.1:{local['clash_mixed_port']} "
          f"https://ipinfo.io")


# ─────────────────────────── 最终汇总 ────────────────────────────

def print_summary(cfg: dict):
    vps = cfg["vps"]
    svc = cfg["proxy_service"]
    pu  = cfg["proxy_user"]
    local = cfg["local"]

    sub_url = f"http://{vps['ip']}:{svc['sub_port']}/config.yaml"

    print(f"""
{C.BOLD}{C.GREEN}
╔══════════════════════════════════════════════════════════════╗
║          代理服务信息汇总 (Proxy Deployment Summary)         ║
╠══════════════════════════════════════════════════════════════╣
║  节点信息                                                    ║
║    类型:    Shadowsocks                                       ║
║    服务器:  {vps['ip']:<47}║
║    端口:    {svc['ss_port']:<47}║
║    加密:    {svc['ss_cipher']:<47}║
║    密码:    {svc['ss_password']:<47}║
║                                                              ║
║  订阅地址                                                    ║
║    {sub_url:<59}║
║                                                              ║
║  SSH 登录                                                    ║
║    ssh -i {vps['ssh_key']:<50}║
║        {pu['username']}@{vps['ip']} -p {vps['ssh_port']:<35}║
║                                                              ║
║  常用维护命令 (在VPS上执行)                                  ║
║    服务状态: systemctl status {SERVICE_RES:<30}║
║    查看日志: journalctl -u {SERVICE_RES} -f{" "*20}║
║    重启服务: systemctl restart {SERVICE_RES:<29}║
║    订阅状态: systemctl status {SUB_SERVICE:<30}║
╚══════════════════════════════════════════════════════════════╝
{C.RESET}""")


# ─────────────────────────── 主入口 ──────────────────────────────

STEP_FUNCS = {
    "init_system":    phase_init_system,
    "setup_firewall": phase_setup_firewall,
    "deploy_gost":    phase_deploy_gost,
    "deploy_service": phase_deploy_service,
    "generate_sub":   phase_generate_sub,
    "start_sub_server": phase_start_sub_server,
    "verify_local":   phase_verify_local,
}


def main():
    parser = argparse.ArgumentParser(description="VPS Proxy Auto-Deployer")
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    parser.add_argument("--step", choices=list(STEP_FUNCS.keys()),
                        help="只执行指定步骤")
    parser.add_argument("--dry-run", action="store_true",
                        help="打印计划，不实际执行")
    parser.add_argument("--yes", "-y", action="store_true",
                        help="跳过交互确认（用于自动化/集成测试）")
    args = parser.parse_args()

    print(f"{C.BOLD}{C.CYAN}")
    print("  VPS Proxy Auto-Deployer")
    print(f"  配置文件: {args.config}")
    if args.dry_run:
        print("  [DRY-RUN 模式，不会实际执行任何操作]")
    print(f"{C.RESET}")

    cfg = load_config(args.config)

    # 确定要执行哪些步骤
    if args.step:
        run_steps = [args.step]
    else:
        run_steps = [s for s, enabled in cfg["steps"].items() if enabled]

    # 本地专有步骤，不需要 SSH
    local_only_steps = {"verify_local"}

    # 需要 SSH 的步骤
    ssh_steps = [s for s in run_steps if s not in local_only_steps]
    local_steps = [s for s in run_steps if s in local_only_steps]

    ssh = None
    if ssh_steps:
        # 高风险操作确认
        if not args.dry_run and not args.yes:
            vps = cfg["vps"]
            print(f"{C.YELLOW}即将连接到 {vps['ip']}:{vps['ssh_port']} 并执行以下步骤:{C.RESET}")
            for s in ssh_steps:
                print(f"  - {s}")
            confirm = input(f"\n{C.BOLD}确认继续？[y/N]{C.RESET} ").strip().lower()
            if confirm != "y":
                print("已取消")
                sys.exit(0)

        ssh = SSHClient(cfg, use_root=True, dry_run=args.dry_run)
        ssh.connect()

    try:
        for s in ssh_steps:
            if s in STEP_FUNCS:
                if s == "verify_local":
                    continue
                STEP_FUNCS[s](ssh, cfg)

        for s in local_steps:
            if s == "verify_local":
                phase_verify_local(cfg)

    except RuntimeError as e:
        error(str(e))
        sys.exit(1)
    finally:
        if ssh:
            ssh.close()

    print_summary(cfg)


if __name__ == "__main__":
    main()
