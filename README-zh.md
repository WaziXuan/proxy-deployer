# proxy-deployer

一个用于自动化部署 VPS 代理链路的工具，目标是把这整套流程收敛成一份 `config.yaml` 和一次执行：

- 通过 SSH 初始化 Linux VPS
- 安装并配置 `gost`
- 暴露两个 Shadowsocks 节点：
  - `VPS-Residential`：转发到住宅 HTTP 代理出口
  - `VPS-Direct`：直接使用 VPS 出口
- 生成 Clash 订阅
- 通过 HTTP 分发订阅
- 在本地通过 Clash 做出口验证

适用链路：

`Clash -> VPS (Shadowsocks/gost) -> 住宅 HTTP 代理 或 VPS 直连出口`

## 项目目的

手动搭这一套链路通常会重复做很多机械工作：

- VPS 初始化
- 防火墙配置
- `gost` 安装
- `systemd` 服务编写
- Clash YAML 生成
- 订阅分发
- 本地验证

`proxy-deployer` 的目的就是把这些步骤变成可重复执行的部署脚本。

## 功能特性

- 使用 `paramiko` 通过 SSH 部署 VPS
- 支持 Debian/Ubuntu，以及基础的 `yum` 系发行版
- 自动创建非 root 服务用户，默认是 `proxyuser`
- 为服务用户部署 SSH 公钥
- 写入基础网络优化 `sysctl`，包含 BBR 配置
- 用 `ufw` 配置 SSH、Shadowsocks、订阅端口
- 自动安装 `gost`
- 部署两个 `systemd` 服务：
  - `gost-residential`
  - `gost-direct`
- 生成带 GEOIP 分流规则的 Clash 订阅
- 用 `python3 -m http.server` 启动轻量订阅服务
- 支持：
  - 全量部署
  - 单步执行
  - `--dry-run` 预览
  - `--yes` 非交互运行
- 提供基于 Docker 的集成测试

## 架构说明

### 住宅节点

```text
Clash -> VPS-Residential (SS) -> gost -> 住宅 HTTP 代理 -> 目标网站
```

### 直连节点

```text
Clash -> VPS-Direct (SS) -> gost -> VPS 直接出站 -> 目标网站
```

### Clash 分流策略

- `GEOIP,private,DIRECT`
- `GEOIP,CN,DIRECT`
- 其余流量走 `Proxy` 组

生成的 `Proxy` 组包含：

- `VPS-Residential`
- `VPS-Direct`
- `DIRECT`

## 仓库结构

```text
proxy-deployer/
|-- deploy.py
|-- config.yaml
|-- README-en.md
|-- README-zh.md
`-- tests/
    |-- Dockerfile.vps
    |-- docker-compose.yml
    |-- mock_proxy.py
    |-- run_integration.py
    |-- test_config.yaml
    `-- test_unit.py
```

## 运行要求

### 本地环境

- Python 3.10+
- 如果要跑集成测试，需要 Docker Desktop
- 如果要使用 `verify_local`，需要 Clash 或兼容客户端
- 用于首次登录 VPS 的 SSH 私钥，或 SSH 密码

### Python 依赖

```bash
python3 -m pip install paramiko pyyaml requests pytest
```

## 配置方式

编辑 `config.yaml`，替换里面的占位符。

关键配置段：

- `vps`
  - VPS IP、SSH 端口、登录用户、SSH 密钥、可选密码
- `proxy_user`
  - 部署到 VPS 上的非 root 服务用户
- `residential_proxy`
  - 上游住宅 HTTP 代理的地址、端口、用户名、密码、协议
- `proxy_service`
  - Shadowsocks 端口、密码、加密方式、订阅端口
- `local`
  - 本地 Clash 端口和 API Secret，用于本地验证
- `steps`
  - 控制每个部署阶段是否执行

### 自动密码生成

如果下面两个字段填的是 `"auto"`，脚本会在运行时自动生成随机密码：

- `proxy_service.ss_password`
- `proxy_service.ss_direct_password`

如果你希望后续长期稳定使用，建议首轮部署完成后改成固定密码。

## 快速开始

### 1. 先检查配置并预览操作

```bash
python3 deploy.py --dry-run
```

这个模式只打印计划执行的动作，不会真的修改 VPS。

### 2. 执行完整部署

```bash
python3 deploy.py --config config.yaml
```

如果你要在非交互环境中运行：

```bash
python3 deploy.py --config config.yaml --yes
```

### 3. 只执行某一个阶段

例如只部署代理服务：

```bash
python3 deploy.py --config config.yaml --step deploy_service
```

可用的步骤名称：

- `init_system`
- `setup_firewall`
- `deploy_gost`
- `deploy_service`
- `generate_sub`
- `start_sub_server`
- `verify_local`

## 部署后会生成什么

### VPS 侧文件和服务

- `gost` 二进制：`/usr/local/bin/gost`
- `systemd` 服务：
  - `/etc/systemd/system/gost-residential.service`
  - `/etc/systemd/system/gost-direct.service`
  - `/etc/systemd/system/proxy-sub-server.service`
- Clash 订阅文件：
  - `/opt/proxy-sub/config.yaml`
- sysctl 配置：
  - `/etc/sysctl.d/99-proxy-opt.conf`

### 订阅地址

```text
http://<VPS_IP>:<SUB_PORT>/config.yaml
```

把这个地址导入 Clash 即可。

## 验证

### 本地验证阶段

`verify_local` 会做两件事：

- 检查订阅地址是否可以访问
- 通过本地 Clash mixed port 请求出口 IP

### 手动验证

```bash
curl --proxy socks5://127.0.0.1:7890 https://api.ipify.org?format=json
curl --proxy socks5://127.0.0.1:7890 https://ipinfo.io
```

如果你的 Clash 端口不是 `7890`，请自行替换。

## 测试

### 单元测试

```bash
pytest tests/test_unit.py
```

### 集成测试

```bash
PYTHONUTF8=1 python3 tests/run_integration.py
```

保留测试容器用于排查：

```bash
PYTHONUTF8=1 python3 tests/run_integration.py --keep
```

补充说明：

- 在 Windows 上，如果 `docker` 不在 `PATH`，集成测试脚本会尝试自动补上 Docker Desktop 的路径。
- 在 Windows 终端里建议加 `PYTHONUTF8=1`，避免命令输出的编码问题。

## 安全提示与限制

这个工具会对目标 VPS 做真实的高权限修改。正式使用前，先通读脚本。

当前限制：

- 不会自动禁用 SSH 密码登录
- 不会自动下载外部 Clash 规则集，比如 `china.yaml`
- 假设目标机器是带 `systemd` 的 Linux VPS
- 主要围绕 `gost + Shadowsocks + Clash` 这一套工作流
- 除 Debian/Ubuntu 外，其它发行版支持较基础

## 推荐使用方式

- 首次登录可以用 `root`
- 部署后的服务使用 `proxyuser` 运行
- SSH 密钥验证通过后，再手动做 SSH 加固
- 不要公开你的订阅地址
- 上生产前，重新检查开放端口

## 后续可扩展方向

- 在密钥登录确认后可选地自动加固 SSH
- 增加更多 Clash 规则方案
- 完善不同发行版支持
- 补齐双节点相关测试覆盖
- 增加更标准的依赖管理方式

## License

MIT License，详见 [LICENSE](LICENSE)。
