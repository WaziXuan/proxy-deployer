"""
单元测试 - 完全 mock，无需网络/VPS/代理
运行：python3 -m pytest tests/test_unit.py -v
"""

import sys
import os
import textwrap
import unittest
from unittest.mock import MagicMock, patch, call

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import yaml
import deploy

# ─────────────────────── 共用 fixture ───────────────────────────

BASE_CFG = {
    "vps": {
        "ip": "1.2.3.4",
        "ssh_port": 22,
        "ssh_user": "root",
        "ssh_key": "/tmp/test_key",
        "ssh_password": "",
        "provider": "test",
    },
    "proxy_user": {"username": "proxyuser"},
    "residential_proxy": {
        "host": "proxy.example.com",
        "port": 12321,
        "username": "testuser",
        "password": "testpass",
        "protocol": "http",
    },
    "proxy_service": {
        "ss_port": 18888,
        "ss_cipher": "aes-256-gcm",
        "ss_password": "TestPassword123",
        "sub_port": 18080,
    },
    "local": {
        "clash_mixed_port": 7890,
        "clash_api_host": "127.0.0.1",
        "clash_api_port": 9090,
        "clash_api_secret": "test-secret",
    },
    "steps": {
        "init_system": True, "setup_firewall": True, "deploy_gost": True,
        "deploy_service": True, "generate_sub": True,
        "start_sub_server": True, "verify_local": True,
    },
}


def make_ssh(dry_run=False):
    """创建一个 mock SSHClient"""
    ssh = MagicMock(spec=deploy.SSHClient)
    ssh.dry_run = dry_run
    ssh.run.return_value = ("", "", 0)
    ssh.put_text.return_value = None
    return ssh


# ─────────────────────── 配置加载 ────────────────────────────────

class TestLoadConfig(unittest.TestCase):

    def test_auto_password_generated(self):
        """ss_password=auto 应自动生成随机密码"""
        cfg_text = yaml.dump({**BASE_CFG,
                              "proxy_service": {**BASE_CFG["proxy_service"],
                                                "ss_password": "auto"}})
        with patch("builtins.open", unittest.mock.mock_open(read_data=cfg_text)):
            cfg = deploy.load_config("fake.yaml")
        pw = cfg["proxy_service"]["ss_password"]
        self.assertNotEqual(pw, "auto")
        self.assertGreater(len(pw), 16)

    def test_fixed_password_preserved(self):
        """显式密码不应被替换"""
        cfg_text = yaml.dump(BASE_CFG)
        with patch("builtins.open", unittest.mock.mock_open(read_data=cfg_text)):
            cfg = deploy.load_config("fake.yaml")
        self.assertEqual(cfg["proxy_service"]["ss_password"], "TestPassword123")

    def test_tilde_expanded_in_key_path(self):
        """ssh_key 中的 ~ 应展开为绝对路径"""
        cfg = {**BASE_CFG, "vps": {**BASE_CFG["vps"], "ssh_key": "~/.ssh/id_rsa"}}
        cfg_text = yaml.dump(cfg)
        with patch("builtins.open", unittest.mock.mock_open(read_data=cfg_text)):
            result = deploy.load_config("fake.yaml")
        self.assertNotIn("~", result["vps"]["ssh_key"])
        self.assertTrue(os.path.isabs(result["vps"]["ssh_key"]))


# ─────────────────────── 命令构造器 ──────────────────────────────

class TestBuildGostCmd(unittest.TestCase):

    def test_contains_listen_port(self):
        cmd = deploy.build_gost_cmd(BASE_CFG)
        self.assertIn("18888", cmd)

    def test_contains_cipher(self):
        cmd = deploy.build_gost_cmd(BASE_CFG)
        self.assertIn("aes-256-gcm", cmd)

    def test_contains_ss_password(self):
        cmd = deploy.build_gost_cmd(BASE_CFG)
        self.assertIn("TestPassword123", cmd)

    def test_contains_proxy_host(self):
        cmd = deploy.build_gost_cmd(BASE_CFG)
        self.assertIn("proxy.example.com", cmd)

    def test_contains_proxy_port(self):
        cmd = deploy.build_gost_cmd(BASE_CFG)
        self.assertIn("12321", cmd)

    def test_contains_proxy_auth(self):
        cmd = deploy.build_gost_cmd(BASE_CFG)
        self.assertIn("testuser", cmd)
        self.assertIn("testpass", cmd)

    def test_uses_http_protocol(self):
        cmd = deploy.build_gost_cmd(BASE_CFG)
        self.assertIn("http://", cmd)


class TestBuildSystemdUnit(unittest.TestCase):

    def test_contains_exec_start(self):
        unit = deploy.build_systemd_unit("/usr/local/bin/gost -L ...", "proxyuser")
        self.assertIn("ExecStart=", unit)

    def test_contains_user(self):
        unit = deploy.build_systemd_unit("/usr/local/bin/gost -L ...", "proxyuser")
        self.assertIn("User=proxyuser", unit)

    def test_restart_policy(self):
        unit = deploy.build_systemd_unit("/usr/local/bin/gost -L ...", "proxyuser")
        self.assertIn("Restart=always", unit)

    def test_wanted_by_multi_user(self):
        unit = deploy.build_systemd_unit("/usr/local/bin/gost -L ...", "proxyuser")
        self.assertIn("WantedBy=multi-user.target", unit)


# ─────────────────────── Clash 订阅生成 ──────────────────────────

class TestBuildClashConfig(unittest.TestCase):

    def setUp(self):
        self.raw = deploy.build_clash_config(BASE_CFG)
        self.parsed = yaml.safe_load(self.raw)

    def test_is_valid_yaml(self):
        self.assertIsInstance(self.parsed, dict)

    def test_proxy_present(self):
        proxies = self.parsed.get("proxies", [])
        self.assertEqual(len(proxies), 1)

    def test_proxy_server_ip(self):
        proxy = self.parsed["proxies"][0]
        self.assertEqual(proxy["server"], "1.2.3.4")

    def test_proxy_port(self):
        proxy = self.parsed["proxies"][0]
        self.assertEqual(proxy["port"], 18888)

    def test_proxy_cipher(self):
        proxy = self.parsed["proxies"][0]
        self.assertEqual(proxy["cipher"], "aes-256-gcm")

    def test_proxy_password(self):
        proxy = self.parsed["proxies"][0]
        self.assertEqual(proxy["password"], "TestPassword123")

    def test_proxy_type_is_ss(self):
        proxy = self.parsed["proxies"][0]
        self.assertEqual(proxy["type"], "ss")

    def test_proxy_groups_present(self):
        groups = self.parsed.get("proxy-groups", [])
        self.assertGreater(len(groups), 0)

    def test_rules_present(self):
        rules = self.parsed.get("rules", [])
        self.assertGreater(len(rules), 0)

    def test_mixed_port_set(self):
        self.assertEqual(self.parsed.get("mixed-port"), 7890)


# ─────────────────────── Phase 1: 系统初始化 ─────────────────────

class TestPhaseInitSystem(unittest.TestCase):

    def _run(self, user_exists=True):
        """执行 phase_init_system，user_exists 控制 id 命令返回值"""
        ssh = make_ssh()

        def run_side(cmd, **kwargs):
            if cmd.startswith("cat /etc/os-release"):
                return "ID=debian", "", 0
            if cmd.startswith(f"id {BASE_CFG['proxy_user']['username']}"):
                return ("uid=1001", "", 0) if user_exists else ("", "no such user", 1)
            return "", "", 0

        ssh.run.side_effect = run_side

        with patch("deploy.read_pubkey", return_value="ssh-ed25519 AAAA test@test"):
            deploy.phase_init_system(ssh, BASE_CFG)
        return ssh

    def test_useradd_called_when_user_missing(self):
        ssh = self._run(user_exists=False)
        cmds = [c.args[0] for c in ssh.run.call_args_list]
        self.assertTrue(any("useradd" in c for c in cmds))

    def test_useradd_not_called_when_user_exists(self):
        ssh = self._run(user_exists=True)
        cmds = [c.args[0] for c in ssh.run.call_args_list]
        self.assertFalse(any("useradd" in c for c in cmds))

    def test_sysctl_conf_uploaded(self):
        ssh = self._run()
        paths = [c.args[0] for c in ssh.put_text.call_args_list]
        self.assertTrue(any("sysctl" in p for p in paths))

    def test_sysctl_applied(self):
        ssh = self._run()
        cmds = [c.args[0] for c in ssh.run.call_args_list]
        self.assertTrue(any("sysctl -p" in c for c in cmds))

    def test_apt_update_called(self):
        ssh = self._run()
        cmds = [c.args[0] for c in ssh.run.call_args_list]
        self.assertTrue(any("update" in c for c in cmds))

    def test_pubkey_uploaded(self):
        ssh = self._run(user_exists=False)
        paths = [c.args[0] for c in ssh.put_text.call_args_list]
        self.assertTrue(any("authorized_keys" in p for p in paths))


# ─────────────────────── Phase 2: 防火墙 ─────────────────────────

class TestPhaseFirewall(unittest.TestCase):

    def setUp(self):
        self.ssh = make_ssh()
        deploy.phase_setup_firewall(self.ssh, BASE_CFG)
        self.cmds = [c.args[0] for c in self.ssh.run.call_args_list]

    def test_ssh_port_allowed(self):
        self.assertTrue(any("22/tcp" in c for c in self.cmds))

    def test_ss_port_tcp_allowed(self):
        self.assertTrue(any("18888/tcp" in c for c in self.cmds))

    def test_ss_port_udp_allowed(self):
        self.assertTrue(any("18888/udp" in c for c in self.cmds))

    def test_sub_port_allowed(self):
        self.assertTrue(any("18080/tcp" in c for c in self.cmds))

    def test_default_deny_incoming(self):
        self.assertTrue(any("deny incoming" in c for c in self.cmds))

    def test_ufw_enabled(self):
        self.assertTrue(any("enable" in c for c in self.cmds))


# ─────────────────────── Phase 4: 服务部署 ───────────────────────

class TestPhaseDeployService(unittest.TestCase):

    def setUp(self):
        self.ssh = make_ssh()
        self.ssh.dry_run = True          # 跳过 sleep 和 active 检查
        deploy.phase_deploy_service(self.ssh, BASE_CFG)
        self.cmds  = [c.args[0] for c in self.ssh.run.call_args_list]
        self.files = {c.args[0]: c.args[1] for c in self.ssh.put_text.call_args_list}

    def test_unit_file_written(self):
        self.assertTrue(any("gost-residential.service" in p for p in self.files))

    def test_unit_contains_gost_cmd(self):
        unit_content = next(v for k, v in self.files.items() if "residential.service" in k)
        self.assertIn("ExecStart=", unit_content)
        self.assertIn("gost", unit_content)

    def test_daemon_reload_called(self):
        self.assertTrue(any("daemon-reload" in c for c in self.cmds))

    def test_service_enabled(self):
        self.assertTrue(any("enable" in c and "gost-residential" in c for c in self.cmds))

    def test_service_started(self):
        self.assertTrue(any("restart" in c and "gost-residential" in c for c in self.cmds))


# ─────────────────────── Phase 5: 订阅文件 ───────────────────────

class TestPhaseGenerateSub(unittest.TestCase):

    def setUp(self):
        self.ssh = make_ssh()
        deploy.phase_generate_sub(self.ssh, BASE_CFG)
        self.files = {c.args[0]: c.args[1] for c in self.ssh.put_text.call_args_list}

    def test_config_yaml_written(self):
        self.assertTrue(any("config.yaml" in p for p in self.files))

    def test_written_content_is_valid_yaml(self):
        content = next(v for k, v in self.files.items() if "config.yaml" in k)
        parsed = yaml.safe_load(content)
        self.assertIsInstance(parsed, dict)

    def test_written_content_has_proxy(self):
        content = next(v for k, v in self.files.items() if "config.yaml" in k)
        parsed = yaml.safe_load(content)
        self.assertIn("proxies", parsed)


# ─────────────────────── 随机密码质量 ────────────────────────────

class TestRandomPassword(unittest.TestCase):

    def test_length(self):
        pw = deploy.random_password(24)
        self.assertEqual(len(pw), 24)

    def test_uniqueness(self):
        passwords = {deploy.random_password() for _ in range(20)}
        self.assertEqual(len(passwords), 20)  # 全部不同

    def test_charset(self):
        import string
        allowed = set(string.ascii_letters + string.digits)
        pw = deploy.random_password(50)
        self.assertTrue(all(c in allowed for c in pw))


if __name__ == "__main__":
    unittest.main(verbosity=2)
