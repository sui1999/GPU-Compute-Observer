# Deployment and operations

## Local configuration

Run commands from the repository root. Initialization, remote deployment and the
agent use ordinary accounts. Only local Docker operations may invoke sudo.
The center does not require an NVIDIA driver.

| Path | Purpose and Linux permissions |
|---|---|
| observer/.env | Center credentials and settings; 600 |
| runtime/ | Local-only state; 700 |
| runtime/servers.json | Actual inventory; 644 inside the private directory |
| runtime/agent_tokens.json | Token SHA256 digests; 644 for the non-root app bind mount |
| runtime/agents/ID.json | Raw per-node token and endpoint; 600 |
| runtime/postgres/ | Persistent database, ownership managed by PostgreSQL |
| runtime/ssh_known_hosts | Confirmed SSH host keys; 600 |

Do not place deployment state in a directory writable by other users. Never
recursively make runtime public or change database ownership for convenience.
The initializer refuses existing state. If setup fails partway through, inspect
the files before recovery instead of blindly deleting or reinitializing them.

Optional `.env` settings include `MONITOR_PORT`, `MONITOR_BIND_ADDRESS`,
`REPORT_TIMEZONE`, `RETENTION_DAYS`, `SAMPLE_INTERVAL_SECONDS`, and
`OFFLINE_AFTER_SECONDS`. Defaults are UTC, 30 days, 5 seconds and 45 seconds.
Run `python3 manage.py up` to apply changed environment variables. Changing only
`POSTGRES_PASSWORD` does not rotate the password of an existing PostgreSQL role.

## Nginx and access control

Docker defaults to `127.0.0.1:12780`. Run Nginx on the same center host and use its
reachable origin for `init --endpoint`. The HTTP example listens on 8080; configure
real TLS and a domain you control for untrusted networks.

```bash
sudo install -d -m 755 /etc/nginx/allowlists
sudo install -m 644 examples/nginx/gpu-dashboard.conf /etc/nginx/allowlists/
sudo install -m 644 examples/nginx/gpu-ingest.conf /etc/nginx/allowlists/
sudo nano /etc/nginx/allowlists/gpu-dashboard.conf
sudo nano /etc/nginx/allowlists/gpu-ingest.conf
sudo install -m 644 examples/nginx/gpu-observer.conf /etc/nginx/conf.d/
sudo nginx -t && sudo systemctl reload nginx
```

Back up existing files before installation; do not overwrite a live configuration
without review. Check that port 8080 is available. Add approved administrator
`allow ADDRESS/32;` entries to the dashboard list and approved node addresses or
narrow CIDRs to the ingest list. The defaults allow only loopback dashboard access
and deny all remote ingestion. Uncommenting documentation addresses will not
authorize your actual machines.

Keep the two lists separate. The server configuration places `deny all` after each
include and permits only POST on the exact ingestion path. The dashboard location
also protects assets, APIs and SSE. Preserve `proxy_buffering off` for live events.
When adding TLS, retain these location rules, supply a real certificate and update
the agent origin accordingly. A proxy on another host needs a separately designed
network path; the bundled example assumes the same host.

Acceptance checks: an empty, tokenless node POST should return 401; actual agent
ingestion returns 202; GET ingestion is 403. A node without dashboard permission
gets 403 there. An approved administrator with valid Basic credentials gets 200.
Unapproved sources get 403. Verify that other hosts cannot connect directly to
Docker port 12780 and check IPv6 mappings too. Allowlists do not encrypt credentials.

## Agent setup and storage

An administrator prepares dependencies, for example on Debian/Ubuntu:

```bash
sudo apt update
sudo apt install python3 cron util-linux procps openssh-server
sudo systemctl enable --now cron ssh
```

Manage the NVIDIA driver according to the node's workload environment. As the
ordinary agent user, verify `nvidia-smi -L` and `id -nG`. The installation parent
must exist, belong to that user, and not be a symlink or group/world-writable.
For remote deployment, record the node's host key locally with
`ssh-keygen -E sha256 -lf /etc/ssh/ssh_host_ed25519_key.pub`.

The default agent directory is `$HOME/gpu-observer`, mode 700, with a mode-600
config. User cron checks once a minute using flock; the agent remains running and
normally submits about every 5 seconds. Failed attempts back off. Successful
submissions are not individually logged.

```bash
tail -n 60 "$HOME/gpu-observer/agent.log"
crontab -l | grep gpu-compute-observer
pgrep -u "$(id -u)" -af gpu_observer_agent.py
python3 "$HOME/gpu-observer/gpu_observer_agent.py" \
  --config "$HOME/gpu-observer/agent.json" --once
```

Adjust paths for custom installations. Exit 0 means one real collection and submit
cycle succeeded. Reinstall or redeploy to update/restart the persistent agent;
the installer replaces only its marked cron entry and matching agent processes.
Do not clear unrelated jobs or grant sudo to inspect other users' `/proc` data.

## Optional dynamic IP reports

The external receiver's server-side source is not included. Monitoring works
without it. For an existing compatible receiver, configure the center:

```dotenv
IP_REPORT_URL=http://host.docker.internal:8578/ip
IP_REPORT_MAX_AGE_SECONDS=900
```

Inventory `ip_report_hostname` must match the receiver registration, which can
differ from the actual SSH hostname. `GET /ip` returns an array with `hostName`,
`iPv4` or `iPv6`, and `lastEchoTime`, optionally address-update timestamps.
Naive times are interpreted as UTC; explicit UTC timestamps are recommended.
Mapped IPv4-in-IPv6 addresses are normalized. Invalid, stale, future or out-of-range
reports are refused by the deployment tool.

```bash
.venv/bin/python manage.py deploy --server node-1 \
  --ip-report-url http://127.0.0.1:8578/ip \
  --user observer --hostname gpu-node-1 --parent /home/observer
```

Use `--allowed-networks` to narrow deployer address validation. The backend uses
`IP_REPORT_ALLOWED_NETWORKS` in `.env`. Neither setting replaces Nginx source
authorization. Optional heartbeat client:

```bash
python3 tools/ip_report_client.py \
  --receiver http://receiver.example.org:8578 --hostname gpu-node-1
```

Register the name with the receiver first. The client only sends bounded echo or
update requests, never network resets. If scheduling heartbeats, keep one cron or
timer and use an interval comfortably below the freshness threshold, such as
5-minute heartbeats with a 15-minute threshold. Manage receiver access control,
persistence, startup and backups separately.

## Optional network-login adapter

Generated configs set `network_login_enabled: false`. Enable it only when approved,
then reinstall/restart the agent. It calls an existing executable `lgn -s` and
expects `IPv4 user:` and `IPv6 user:` lines. `no user` is a successful logged-out
query; timeouts are not. Timeout is 5 seconds, with approximately 30-second caching.
There is no automatic login. Unavailability does not prevent GPU collection.

## Dashboard password rotation

The dashboard has one shared HTTP Basic account, without built-in expiry,
first-login changes, password history or RBAC. Use a unique strong password and
manage rotation and handover through your password manager.

```bash
python3 -c 'import getpass,hashlib; print(hashlib.sha256(getpass.getpass("New password: ").encode()).hexdigest())'
```

Edit `VIEWER_PASSWORD_SHA256` and optionally `VIEWER_USERNAME` in `observer/.env`,
retain mode 600 and all other settings, then run `python3 manage.py up`. A plain
container restart does not reload environment variables. Verify the new password
works and the old one fails; use a private browser window to bypass Basic caches.
The hash helper itself does not validate strength: retain the initializer's
12-character, three-character-class minimum when rotating manually.

SSH passwords, viewer passwords, database passwords and agent tokens are separate
credentials. Rotate a node token by updating its raw config, central hash mapping
and remote config together. Recreate app after atomically replacing bind-mounted
config files. Plan a short maintenance window and retain a rollback copy.

## Adding nodes

Before first initialization, edit the example inventory. For an existing instance:

1. Back up local state and add a unique node to `runtime/servers.json`.
2. Generate a new token privately with `secrets.token_urlsafe(32)`; add only its
   SHA256 digest to `runtime/agent_tokens.json` under that ID.
3. Create `runtime/agents/NEW_ID.json` following an existing config, with the raw
   token there only, mode 600.
4. Validate JSON, paths and allowlists. Recreate app so replaced bind mounts are
   refreshed; use Compose `--force-recreate app` when necessary.
5. Install the new agent and verify ongoing samples without disturbing other nodes.

The UI builds filters from the inventory. To remove a node, stop its agent, revoke
its token and allowlist access, then update inventory; retain history as required.

## Backups and recovery

Run binary dump commands in a Linux shell on the center. Back up `.env`, runtime
configuration and agent files, proxy config, source revision and image IDs.
Do not treat a normal copy of a running PostgreSQL data directory as a consistent
backup, or recursively chown it to simplify archiving.

```bash
umask 077
mkdir -p backups
docker compose -p gpu-compute-observer --env-file observer/.env \
  -f observer/docker-compose.yml exec -T db \
  pg_dump -U gpu_observer -d gpu_observer -Fc > backups/database.dump
```

Prefix Docker commands with local sudo if required. Check exit 0, nonempty output
and `pg_restore --list`; encrypt backups and keep a protected off-host copy.
Do not pipe binary dumps through older PowerShell text redirection.

Rehearse in a separate database first. Production restoration replaces current
data with the backup point: obtain a maintenance window and preserve current state.
Stop app but keep db running, verify the dump path, then restore:

```bash
docker compose -p gpu-compute-observer --env-file observer/.env \
  -f observer/docker-compose.yml stop app
docker compose -p gpu-compute-observer --env-file observer/.env \
  -f observer/docker-compose.yml exec -T db \
  pg_restore -U gpu_observer -d gpu_observer --clean --if-exists \
  --no-owner --exit-on-error --single-transaction < backups/database.dump
```

Only after success run `python3 manage.py up` and verify health, authentication and
new samples. Never use `down -v`, delete database files or rerun init as an auth fix.

## Updates and migration

Back up and tag the current app image before pulling changes. Run
`python3 manage.py up` after updating source. Center-only changes do not require
reinstalling every agent. Roll back using the saved image and compatible schema.
Use the same `gpu-compute-observer` Compose project name for direct commands.

This public layout is not an in-place upgrader for an existing site-specific
deployment. Restore into a separate test environment, reconcile inventory and
credentials, then switch proxy and agent endpoints. Do not overwrite a live
database or `.env` with the public templates.

## Diagnostics

| Symptom | Check |
|---|---|
| Dashboard 401 | Basic credentials, recreated container, browser cache |
| 403 | Proxy source/method rules or token/node mismatch; distinguish in proxy logs |
| 502 | Loopback listener and app/database health |
| Empty POST 401 | Expected unauthenticated probe, not proof of valid token ingestion |
| jq parse failure | HTTP status and content type first; 401 returns plain text |
| Missing agent log | Actual install path and user cron; do not create an empty dummy log |
| Running agent but offline | Ongoing samples and center/node NTP synchronization |
| Stale IP report | Heartbeats, registered name, receiver and clock |
| Network-login query error | Optional adapter timeout/format; distinct from GPU connectivity |

Current liveness uses agent sample time. Only skew over 300 seconds is normalized,
so smaller skew can exceed the 45-second offline threshold. Keep all clocks
synchronized with an approved NTP source. Changing time zones or adding eight
hours does not fix an incorrect absolute clock. UTC database timestamps and local
display time can legitimately differ.
