# GPU Compute Observer

[中文说明](README.zh-CN.md) · [Deployment and operations](docs/DEPLOYMENT.en.md) · [Security](SECURITY.md)

A lightweight, push-based monitor for Linux NVIDIA GPU servers. An ordinary-user
Python agent sends metrics to a FastAPI center; PostgreSQL stores history and a
Chinese dashboard refreshes through Server-Sent Events. The center does not need
a GPU, CUDA, or SSH access during normal monitoring.

## Features

- GPU utilization, memory, temperature, power, compute processes and 24-hour charts.
- Host CPU, RAM and local persistent filesystem usage; day, 7-day and 30-day views.
- Per-node Bearer tokens, a password-protected dashboard, and optional separate
  administrator/ingestion IP allowlists through Nginx.
- Configurable inventory and installation paths; no fixed laboratory topology.
- Optional integration with an existing IP-report receiver for dynamic addresses.
- Optional read-only `lgn -s` status adapter, disabled by default.

The interface is currently Chinese; both deployment READMEs are provided. This is
a monitoring tool, with no scheduling, GPU occupation, account administration,
automatic login or network-reset functionality.

## Requirements

| Machine | Requirements |
|---|---|
| Center | Linux recommended; Python 3.10+, Docker Engine and Compose v2 |
| GPU node | Linux, Python 3.10+, working NVIDIA driver/`nvidia-smi`, cron, util-linux (`flock`), procps |
| Optional remote deployment | SSH server on nodes; Paramiko installed on the center |
| Optional public-facing proxy | Nginx and a valid HTTPS configuration or approved encrypted tunnel |

Use an ordinary account for initialization and agents. The CLI uses a working
Docker context first and otherwise invokes local `sudo docker` on Linux. It never
grants Docker or sudo privileges to the agent account.

## Quick start

On the center, clone the repository and edit the example inventory **before init**:

```bash
git clone https://github.com/sui1999/GPU-Compute-Observer.git
cd GPU-Compute-Observer
nano examples/servers.json
python3 manage.py init
python3 manage.py up
```

Initialization asks for an origin reachable from nodes, such as
`https://monitor.example.org`, and a new dashboard password. It generates distinct
random node tokens, a database password and local state. No default password is
shipped. Node IDs must be unique; `all` is reserved. Set each name and expected GPU
count in the inventory; the node filter is generated automatically.

By default Docker listens **only on `127.0.0.1:12780`**. Check locally:

```bash
curl -f http://127.0.0.1:12780/healthz
python3 manage.py status
```

For a local-only trial, set the initialization origin to `http://127.0.0.1:12780`
and use an agent on that same host. Agents on other machines require a reachable
proxy or explicitly approved listener. Setting `--endpoint` does not change the
listener. See [Nginx and access control](docs/DEPLOYMENT.en.md#nginx-and-access-control)
before exposing the service. An SSH tunnel can provide private browser access:

```bash
ssh -L 12780:127.0.0.1:12780 administrator@center.example.org
```

Then open `http://127.0.0.1:12780/` and use the username (default `gpu-viewer`) and
password selected at initialization. The tunnel is for that client, not a general
route for remote agents.

### Install an agent

Copy **only that node's** `runtime/agents/node-1.json` to the node using a secure
channel. On the node, clone the same source and run as an ordinary Linux user:

```bash
python3 manage.py install-agent --config /secure/path/node-1.json
```

Default installation is `$HOME/gpu-observer`. Override with
`--directory /your/owned/storage/gpu-observer`; its parent must already exist and
be writable. The installer starts the agent and adds a user cron entry. Cron
checks once a minute; the running process normally submits about every 5 seconds.

Alternatively deploy from the center over verified SSH:

```bash
python3 -m venv .venv
.venv/bin/pip install -r observer/tools/requirements.txt
.venv/bin/python manage.py deploy --server node-1 \
  --host gpu-node.example.org --user observer \
  --hostname gpu-node-1 --parent /home/observer
```

`--hostname` must match the node's actual `hostname` output. Verify the displayed
SSH fingerprint locally before accepting it. Use `--key /path/to/key` for an
explicit key or `--password` to prompt without storing an SSH password. Deployment
checks that the remote account is not root and has no common privileged groups.

## Daily commands

```bash
python3 manage.py status     # Containers
python3 manage.py logs       # Follow center application logs
python3 manage.py up         # Build/recreate changed application and start
python3 manage.py stop       # Stop containers; retain persistent data
python3 manage.py deploy --help
```

The commands work from any directory when invoked with the absolute path to
`manage.py`. Back up before updates. Never run `init` to change a password or repair
a running deployment: it deliberately refuses existing state.

## Files

```text
manage.py                        Common deployment CLI
examples/servers.json             Generic inventory template
examples/nginx/                  Proxy and separate allowlist examples
observer/agent/                  Unprivileged Linux agent and installer
observer/backend/                FastAPI backend and container image
observer/frontend/               Dashboard assets
observer/tools/                  Verified SSH deployer and IP-report parser
observer/tests/                  Agent and parser tests
tools/ip_report_client.py        Optional heartbeat client, no network resets
tools/check_publication.py       Scan tracked release files before publication
runtime/                        LOCAL ONLY: inventory, tokens, configs, database
observer/.env                    LOCAL ONLY: center credentials and settings
```

## Configuration and maintenance

See [the operations guide](docs/DEPLOYMENT.en.md) for proxy setup, password
rotation, backups, adding nodes, dynamic IP integration, rollback and diagnostics.
Inventory examples contain documentation values; generated local state is ignored
by Git. Image archives, legacy logs, personal handover files, SSH material and
site-specific network recovery scripts are excluded from this repository.

Online status currently uses the agent's sample timestamp with a 45-second
threshold. Keep the center and nodes synchronized with NTP: clock skew can cause
false offline status even while samples arrive. The default history retention is
30 days. Busy/idle means GPU memory strictly above 50 MB, not authorization to use
the GPU. The UI shows persistent disks larger than 100 GiB; smaller disks are still
collected.

## Development

```bash
python3 -m unittest discover -s observer/tests -v
python3 -m unittest discover -s tests -p 'test_*.py' -v
python3 tools/check_publication.py
```

GitHub Actions runs unit tests, builds the center image and exercises an actual
PostgreSQL-backed ingest/dashboard flow. See [SECURITY.md](SECURITY.md) before
sharing diagnostics or deploying on a network with other users.
