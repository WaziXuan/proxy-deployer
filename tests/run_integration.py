"""
集成测试运行器
==============
1. 启动 Docker Compose（vps-sim + proxy-sim）
2. 等待 SSH 可达
3. 运行 deploy.py --config tests/test_config.yaml
4. 在容器内验证关键文件和服务状态
5. 清理容器

依赖：Docker Desktop 已运行，paramiko pyyaml requests 已安装

用法：
  python3 tests/run_integration.py
  python3 tests/run_integration.py --keep   # 测试后保留容器（方便手动检查）
"""

import argparse
import os
import shutil
import subprocess
import sys
import time

import paramiko

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR  = os.path.dirname(TESTS_DIR)

# Windows Docker Desktop 不在默认 PATH，自动补全
if not shutil.which("docker"):
    _win_docker = r"C:\Program Files\Docker\Docker\resources\bin"
    if os.path.isdir(_win_docker):
        os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + _win_docker

# ─────────────────────────────────────────────────────────────────

def run(cmd, cwd=None, check=True):
    print(f"  $ {cmd}")
    result = subprocess.run(
        cmd, shell=True, cwd=cwd or ROOT_DIR,
        capture_output=True, text=True,
        encoding='utf-8', errors='replace',
    )
    if result.stdout.strip():
        print(result.stdout.strip())
    if result.stderr.strip() and result.returncode != 0:
        print(result.stderr.strip(), file=sys.stderr)
    if check and result.returncode != 0:
        raise RuntimeError(f"命令失败: {cmd}")
    return result.stdout.strip()


def wait_for_ssh(host, port, user, password, timeout=30):
    print(f"  等待 SSH 就绪 ({host}:{port})...", end="", flush=True)
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            client.connect(host, port=port, username=user,
                           password=password, timeout=3,
                           banner_timeout=5)
            client.close()
            print(" OK")
            return
        except Exception:
            print(".", end="", flush=True)
            time.sleep(1)
    raise TimeoutError(f"SSH {host}:{port} 在 {timeout}s 内未就绪")


def ssh_run(host, port, user, password, cmd):
    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(host, port=port, username=user, password=password, timeout=10)
    _, stdout, stderr = client.exec_command(cmd, timeout=15)
    rc  = stdout.channel.recv_exit_status()
    out = stdout.read().decode(errors="replace").strip()
    client.close()
    return out, rc


def check(label, condition, detail=""):
    status = "\033[92mPASS\033[0m" if condition else "\033[91mFAIL\033[0m"
    suffix = f"  ({detail})" if detail else ""
    print(f"  [{status}] {label}{suffix}")
    return condition


# ─────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="测试后保留容器")
    args = parser.parse_args()

    compose_file = os.path.join(TESTS_DIR, "docker-compose.yml")
    test_cfg     = os.path.join(TESTS_DIR, "test_config.yaml")

    print("\n\033[1m=== 集成测试开始 ===\033[0m\n")

    # ── 1. 启动容器 ──────────────────────────────────────────────
    print("▶ 启动 Docker 容器...")
    run(f"docker compose -f {compose_file} up -d --build")

    try:
        # ── 2. 等待 SSH ──────────────────────────────────────────
        print("\n▶ 等待 SSH 就绪...")
        wait_for_ssh("127.0.0.1", 2222, "root", "testroot")

        # ── 3. 运行部署 ──────────────────────────────────────────
        print("\n▶ 运行 deploy.py...")
        deploy_cmd = (
            f"python3 {os.path.join(ROOT_DIR, 'deploy.py')} "
            f"--config {test_cfg} --yes"
        )
        try:
            run(deploy_cmd)
            deploy_ok = True
        except RuntimeError as e:
            print(f"  deploy.py 返回错误: {e}")
            deploy_ok = False

        # ── 4. 验证容器内文件 ────────────────────────────────────
        print("\n▶ 验证容器内文件和状态...")
        results = []

        out, rc = ssh_run("127.0.0.1", 2222, "root", "testroot",
                          "cat /opt/proxy-sub/config.yaml")
        results.append(check("订阅文件存在", rc == 0))
        results.append(check("订阅文件含 proxies 字段", "proxies:" in out))
        results.append(check("订阅文件含节点 IP", "127.0.0.1" in out))
        results.append(check("订阅文件含 SS 密码",
                             "IntegrationTestPassword" in out))

        out, rc = ssh_run("127.0.0.1", 2222, "root", "testroot",
                          "cat /etc/systemd/system/gost-residential.service")
        results.append(check("systemd unit 文件存在", rc == 0))
        results.append(check("unit 文件含 gost 命令", "gost" in out))
        results.append(check("unit 文件含 SS 密码",
                             "IntegrationTestPassword" in out))

        out, rc = ssh_run("127.0.0.1", 2222, "root", "testroot",
                          "cat /etc/sysctl.d/99-proxy-opt.conf")
        results.append(check("sysctl 优化文件存在", rc == 0))

        out, rc = ssh_run("127.0.0.1", 2222, "root", "testroot",
                          "cat /home/proxyuser/.ssh/authorized_keys 2>/dev/null || echo MISSING")
        results.append(check("proxyuser 公钥已部署", "MISSING" not in out))

        # ── 5. 检查订阅 HTTP 可达性 ──────────────────────────────
        print("\n▶ 验证订阅 HTTP 服务...")
        import requests
        try:
            r = requests.get("http://127.0.0.1:18080/config.yaml", timeout=5)
            results.append(check("订阅 HTTP 可访问", r.status_code == 200,
                                 f"HTTP {r.status_code}"))
            import yaml
            parsed = yaml.safe_load(r.text)
            results.append(check("订阅响应是合法 YAML", isinstance(parsed, dict)))
        except Exception as e:
            results.append(check("订阅 HTTP 可访问", False, str(e)))

        # ── 汇总 ────────────────────────────────────────────────
        passed = sum(results)
        total  = len(results)
        print(f"\n\033[1m结果: {passed}/{total} 通过\033[0m")
        if passed == total:
            print("\033[92m所有检查通过 ✓\033[0m")
        else:
            print("\033[91m有检查未通过，请查看上方日志\033[0m")
            sys.exit(1)

    finally:
        if not args.keep:
            print("\n▶ 清理容器...")
            run(f"docker compose -f {compose_file} down -v", check=False)
        else:
            print("\n▶ [--keep] 容器保留，手动清理：")
            print(f"  docker compose -f {compose_file} down -v")


if __name__ == "__main__":
    main()
