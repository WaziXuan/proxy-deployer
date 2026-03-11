# proxy-deployer

Automate a full VPS proxy deployment workflow:

- initialize a Linux VPS over SSH
- install and configure `gost`
- expose two Shadowsocks nodes:
  - `VPS-Residential`: forwarded to a residential HTTP proxy
  - `VPS-Direct`: direct egress from the VPS
- generate a Clash subscription
- serve the subscription over HTTP
- verify the local exit path through Clash

This project is designed for the workflow:

`Clash -> VPS (Shadowsocks/gost) -> residential HTTP proxy or direct VPS egress`

## Why this exists

Setting up this chain manually is repetitive and error-prone:

- VPS bootstrap
- firewall rules
- `gost` installation
- `systemd` service creation
- Clash YAML generation
- subscription hosting
- local verification

`proxy-deployer` turns that into one repeatable script driven by a single `config.yaml`.

## Features

- SSH-based VPS bootstrap with `paramiko`
- Supports Debian/Ubuntu and basic `yum`-style distributions
- Creates a non-root service user (`proxyuser` by default)
- Deploys SSH public key for the service user
- Applies basic network `sysctl` tuning, including BBR settings
- Configures `ufw` for SSH, Shadowsocks, and subscription ports
- Installs `gost`
- Deploys two `systemd` services:
  - `gost-residential`
  - `gost-direct`
- Generates a Clash subscription with GEOIP-based rules
- Starts a lightweight subscription server via `python3 -m http.server`
- Supports:
  - full run
  - single-step execution
  - dry-run mode
  - non-interactive mode with `--yes`
- Includes Docker-based integration tests

## Architecture

### Residential node

```text
Clash -> VPS-Residential (SS) -> gost -> residential HTTP proxy -> target site
```

### Direct node

```text
Clash -> VPS-Direct (SS) -> gost -> direct VPS egress -> target site
```

### Clash rule strategy

- `GEOIP,private,DIRECT`
- `GEOIP,CN,DIRECT`
- everything else goes to the `Proxy` group

The generated `Proxy` group contains:

- `VPS-Residential`
- `VPS-Direct`
- `DIRECT`

## Repository layout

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

## Requirements

### Local machine

- Python 3.10+
- Docker Desktop if you want to run integration tests
- Clash or a compatible client if you want to use `verify_local`
- SSH private key, or SSH password for initial bootstrap

### Python packages

Install dependencies manually:

```bash
python3 -m pip install paramiko pyyaml requests pytest
```

## Configuration

Edit `config.yaml` and replace the placeholder values.

Important sections:

- `vps`
  - VPS IP, SSH port, login user, SSH key, optional password
- `proxy_user`
  - non-root service user created on the VPS
- `residential_proxy`
  - upstream HTTP proxy host, port, username, password, protocol
- `proxy_service`
  - Shadowsocks ports, passwords, cipher, subscription port
- `local`
  - Clash ports and API secret for local verification
- `steps`
  - enable or disable individual deployment phases

### Password generation

If either of these fields is set to `"auto"`, the script generates a random password at runtime:

- `proxy_service.ss_password`
- `proxy_service.ss_direct_password`

For stable long-term usage, replace generated values with fixed passwords after the first deployment.

## Quick start

### 1. Review and edit config

```bash
python3 deploy.py --dry-run
```

Dry-run prints the planned operations without changing the VPS.

### 2. Run a full deployment

```bash
python3 deploy.py --config config.yaml
```

For CI or non-interactive usage:

```bash
python3 deploy.py --config config.yaml --yes
```

### 3. Run only one step

Example:

```bash
python3 deploy.py --config config.yaml --step deploy_service
```

Available step names:

- `init_system`
- `setup_firewall`
- `deploy_gost`
- `deploy_service`
- `generate_sub`
- `start_sub_server`
- `verify_local`

## What gets deployed

### VPS-side files and services

- `gost` binary: `/usr/local/bin/gost`
- systemd units:
  - `/etc/systemd/system/gost-residential.service`
  - `/etc/systemd/system/gost-direct.service`
  - `/etc/systemd/system/proxy-sub-server.service`
- generated Clash subscription:
  - `/opt/proxy-sub/config.yaml`
- sysctl config:
  - `/etc/sysctl.d/99-proxy-opt.conf`

### Generated subscription URL

```text
http://<VPS_IP>:<SUB_PORT>/config.yaml
```

Import that URL into Clash.

## Verification

### Local verification phase

`verify_local` does two things:

- checks whether the subscription is reachable
- tries to query the exit IP through the local Clash mixed port

### Manual verification

```bash
curl --proxy socks5://127.0.0.1:7890 https://api.ipify.org?format=json
curl --proxy socks5://127.0.0.1:7890 https://ipinfo.io
```

Adjust the port if your Clash mixed port differs from the default.

## Testing

### Unit tests

```bash
pytest tests/test_unit.py
```

### Integration tests

```bash
PYTHONUTF8=1 python3 tests/run_integration.py
```

Keep the test containers for inspection:

```bash
PYTHONUTF8=1 python3 tests/run_integration.py --keep
```

Notes:

- On Windows, the integration runner tries to append Docker Desktop's binary path automatically if `docker` is not on `PATH`.
- `PYTHONUTF8=1` is recommended on Windows terminals to avoid encoding problems in command output.

## Safety and limitations

This tool makes real, privileged changes to the target VPS. Review the script before using it.

Current limitations:

- does not automatically disable SSH password login
- does not download external Clash rule sets such as `china.yaml`
- assumes a Linux VPS with `systemd`
- focuses on a `gost + Shadowsocks + Clash` workflow
- has only basic distro branching beyond Debian/Ubuntu

## Recommended usage model

- first login can use `root`
- deployed services run as `proxyuser`
- after validating SSH key login, harden SSH manually
- keep generated subscription private
- review firewall ports before using the server in production

## Roadmap

- optional SSH hardening after successful key deployment
- richer Clash rule options
- stronger distro support
- more test coverage for dual-node configuration
- packaged dependency management

## License

MIT License. See [LICENSE](LICENSE) for details.
