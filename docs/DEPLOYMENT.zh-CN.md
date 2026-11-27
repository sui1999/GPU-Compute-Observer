# 部署与运维

## 配置位置

所有命令从项目根目录执行。仅 `up/status/logs/stop` 可能请求本机 Docker sudo；
初始化、SSH 分发及节点 Agent 始终使用普通用户。中心本身无需安装 NVIDIA 驱动。

初始化后生成：

| 路径 | 内容与权限 |
|---|---|
| observer/.env | 数据库密码、网页账号及密码哈希，600 |
| runtime/ | 本地运行目录，700 |
| runtime/servers.json | 实际节点清单，644，父目录仍为 700 |
| runtime/agent_tokens.json | 每台 Token 的 SHA256，644 以便非 root 容器读取 |
| runtime/agents/ID.json | 每台原始 Token 和上报地址，600 |
| runtime/postgres/ | PostgreSQL 持久数据；由容器管理所有者 |
| runtime/ssh_known_hosts | 首次分发后生成的 SSH 信任记录，600 |

部署目录不要放进其他用户可写的共享路径。初始化配置失败时保留现场检查；
程序不会主动覆盖残留目录。不要将整个 `runtime` 递归改成公共可读，也不要递归更改数据库所有者。

可在 `observer/.env` 设置 `MONITOR_PORT`、`MONITOR_BIND_ADDRESS`、`REPORT_TIMEZONE`、
`RETENTION_DAYS`、`SAMPLE_INTERVAL_SECONDS`、`OFFLINE_AFTER_SECONDS` 等。
默认 UTC 时区、5 秒采样、30 天历史。修改容器环境后执行 `python3 manage.py up` 使其重建生效。
数据库已有数据时，仅改 `.env` 的数据库密码不会修改 PostgreSQL 内部角色密码。

## 代理和白名单

默认 Docker 监听 `127.0.0.1:12780`。在同一中心主机安装 Nginx，
将代理入口作为初始化 `--endpoint`；例子采用 `http://center.example.org:8080`，
实际部署应按网络要求提供 HTTPS。使用真正的证书和自有域名，不能原样复制示例域名。

```bash
sudo install -d -m 755 /etc/nginx/allowlists
sudo install -m 644 examples/nginx/gpu-dashboard.conf /etc/nginx/allowlists/
sudo install -m 644 examples/nginx/gpu-ingest.conf /etc/nginx/allowlists/
sudo nano /etc/nginx/allowlists/gpu-dashboard.conf
sudo nano /etc/nginx/allowlists/gpu-ingest.conf
sudo install -m 644 examples/nginx/gpu-observer.conf /etc/nginx/conf.d/
sudo nginx -t && sudo systemctl reload nginx
```

管理员文件加 `allow 获准管理员IP/32;`；上报文件加节点 IP 或获准的最窄网段。
示例默认只允许本机查看后台、拒绝所有远程上报，必须主动填写真实批准来源。
配置文件修改前备份，已有同名文件不能直接覆盖。确认示例 8080 未被其他业务占用。
TLS 部署时修改 `listen`、域名和证书，并保持两个 location 的鉴权和白名单。

管理员来源与节点来源分开维护，两个名单中不写 `deny all`；代理的 location 已在引用后统一拒绝。
`GET /api/v1/ingest` 应被拒绝，只有 POST 可进入上报接口。
Nginx 的后台名单同时覆盖网页、静态资源、仪表盘和 SSE。
保持 `proxy_buffering off` 以便实时事件及时到达。

验收：节点无 Token 的空 POST 应 401，真实 Agent 成功为 202，
节点访问后台通常 403，获准管理员带正确网页凭据为 200。
未获准来源为 403。还应从其他主机确认无法直接连接中心 12780，排除绕过代理的映射和 IPv6 监听。
IP 白名单不提供加密；不要在不可信网络上明文传输 Basic 或 Bearer 凭据。

## 节点安装与路径

管理员安装系统依赖（以 Debian/Ubuntu 为例）：

```bash
sudo apt update
sudo apt install python3 cron util-linux procps openssh-server
sudo systemctl enable --now cron ssh
```

驱动单独按训练环境规划，不为了监控盲目升级 CUDA。
以普通采集账号检查 `nvidia-smi -L`、`id -nG`。
安装目录由该账号拥有，不能是符号链接或其他用户可写的公共目录。
远程分发前，在节点本地记录 `ssh-keygen -E sha256 -lf /etc/ssh/ssh_host_ed25519_key.pub`。
新地址首次连接仍需核验指纹；密钥变化先确认机器身份。

Agent 默认写入 `$HOME/gpu-observer`，目录 700、配置 600。
cron 每分钟使用 `flock` 启动常驻进程；成功上报不逐条写日志，失败有退避重试。

```bash
tail -n 60 "$HOME/gpu-observer/agent.log"
crontab -l | grep gpu-compute-observer
pgrep -u "$(id -u)" -af gpu_observer_agent.py
python3 "$HOME/gpu-observer/gpu_observer_agent.py" \
  --config "$HOME/gpu-observer/agent.json" --once
```

自定义目录时以上路径同步替换。退出 0 代表一次真实采集与提交成功；
`--once` 不作为常驻进程启动方式。更新 Agent 使用同一安装命令或重新 SSH 分发，
安装器只替换自己的 cron 标记和匹配的进程，不清空其他定时任务。
查看其他用户进程信息可能受 `/proc` 权限限制，应接受 unknown，不增加 sudo。

## 可选 IP 汇报

本仓库不包含原有外部接收服务的服务端源码，因此默认不依赖 8578 服务。
已有兼容接收端时，向中心 `.env` 加入：

```dotenv
IP_REPORT_URL=http://host.docker.internal:8578/ip
IP_REPORT_MAX_AGE_SECONDS=900
```

清单中的 `ip_report_hostname` 必须等于接收端登记名，可以不同于 SSH 系统主机名。
`GET /ip` 返回数组，包含 `hostName`、`iPv4` 或 `iPv6`、`lastEchoTime`，
可选 `iPv4UpdateTime`/`iPv6UpdateTime`。时间无时区时按 UTC 解析，建议接收端明确返回 UTC。
IPv4 映射 IPv6 会归一化；超时、未来和非获准地址被拒绝。

```bash
.venv/bin/python manage.py deploy --server node-1 \
  --ip-report-url http://127.0.0.1:8578/ip \
  --user observer --hostname gpu-node-1 --parent /home/observer
```

可通过 `--allowed-networks` 缩小报告地址范围。网页后台读取的限制由 `.env` 的
`IP_REPORT_ALLOWED_NETWORKS` 设置，SSH 分发参数和 Nginx 来源白名单是另外两层配置。
不要因部署工具能解析某网段，就认为后台应授权整个网段。

可选的有界心跳客户端：

```bash
python3 tools/ip_report_client.py \
  --receiver http://receiver.example.org:8578 --hostname gpu-node-1
```

接收端需先登记该报告名。只有 echo/update 协议客户端，无网卡重启逻辑。
需要周期任务时使用一个已有 cron/timer，避免重复；建议心跳间隔小于新鲜度阈值，
例如 5 分钟心跳配 15 分钟阈值。接收端认证、防火墙、程序、数据和备份由其管理员独立维护。

## 可选网络登录状态

生成的 Agent 配置默认 `network_login_enabled: false`。
获准后可改为 true 并重装/重启 Agent。仅支持本机已安装、普通用户可执行的
`lgn -s` 输出适配，要求同时出现 `IPv4 user:` 和 `IPv6 user:`。
`no user` 表示查询成功但未登录；超时不是未登录。
默认查询超时 5 秒、缓存约 30 秒。该集成不可用不影响 GPU 监控，不执行自动登录。

## 修改网页登录密码

这是单个共享 HTTP Basic 查看账号，无内置强制过期、首次登录改密或多角色管理。
使用独立强密码，按实验室策略人工轮换并通过密码管理器交接。

```bash
python3 -c 'import getpass,hashlib; print(hashlib.sha256(getpass.getpass("New password: ").encode()).hexdigest())'
```

用编辑器修改 `.env` 的 `VIEWER_PASSWORD_SHA256`，需要时修改 `VIEWER_USERNAME`；
保留数据库和 Token 配置，保持文件 600，执行 `python3 manage.py up`。
不要只 restart 旧容器。验证新密码成功、旧密码失败，用无痕窗口排除浏览器缓存。
此便捷哈希命令不做密码强度检查，轮换时保持至少 12 字符且至少三类字符。

SSH 密码、网页登录密码、数据库密码和 Agent Token 是四套独立凭据。
轮换 Agent Token 时，配对更新该节点原始配置、中央 SHA256 哈希和远端配置；
替换 bind mount 文件后重建 app，安排短维护窗口并保留回滚副本。

## 增加节点

初次部署前编辑示例清单即可。已有部署不要重新 init：

1. 备份本地状态，向 `runtime/servers.json` 添加唯一 ID、名称、GPU 数和可选 IP 报告名。
2. 在私密终端用 `secrets.token_urlsafe(32)` 生成新 Token，只把 SHA256 加入 `runtime/agent_tokens.json`。
3. 参照已有 Agent 配置创建 `runtime/agents/新ID.json`，Token 原值仅放该文件，权限 600。
4. 检查 JSON、白名单和目录，执行 `python3 manage.py up` 使 app 重新挂载清单；必要时用 Compose 的 `--force-recreate app`。
5. 安装新节点，确认样本连续到达，原节点不受影响。

前端从实时节点清单生成筛选，不需要硬编码服务器名称。
移除节点时先停止该 Agent、撤销其 Token 和白名单，再更新清单；历史数据按保留策略处理。

## 备份与恢复

以下在中心 Linux shell 执行。备份 `observer/.env`、完整 `runtime` 中的配置和 Agent 文件、
代理配置及版本信息；数据库用逻辑备份，不把运行中的 postgres 目录普通复制当成可靠备份。
数据库持久文件可能由容器 UID 所有，不能为了打包方便递归 chown。

```bash
umask 077
mkdir -p backups
docker compose -p gpu-compute-observer --env-file observer/.env \
  -f observer/docker-compose.yml exec -T db \
  pg_dump -U gpu_observer -d gpu_observer -Fc > backups/database.dump
```

若当前用户无 Docker 权限，给命令加本机 `sudo`。确认退出 0、文件非空，再用
`pg_restore --list` 检查格式；配置和 dump 含敏感数据，应加密保存到受控外部位置。
不要在 PowerShell 旧版中用重定向搬运二进制 dump。

先在独立数据库做恢复演练。正式恢复会回到备份时间点，应取得维护授权并先备份当前状态：
停止 app，db 保持运行，核对实际 dump 路径，再执行：

```bash
docker compose -p gpu-compute-observer --env-file observer/.env \
  -f observer/docker-compose.yml stop app
docker compose -p gpu-compute-observer --env-file observer/.env \
  -f observer/docker-compose.yml exec -T db \
  pg_restore -U gpu_observer -d gpu_observer --clean --if-exists \
  --no-owner --exit-on-error --single-transaction < backups/database.dump
```

恢复成功后 `python3 manage.py up`，验证健康、登录和各节点的新样本。
不要执行 `down -v`、删除数据库或通过 init 修复认证问题。

## 更新与回滚

更新前备份，记录正在运行的镜像 ID，并给旧 app 镜像加回滚标签。
拉取新代码后 `python3 manage.py up`；只更新中心不需要全部重装 Agent。
回滚时使用保存的旧镜像及与之兼容的数据库结构。
使用 Compose 参数直接指定项目名时，必须保持 `gpu-compute-observer`，避免启动第二套实例。

本公开版使用新的运行目录布局，不是旧现场部署的原地升级器。
已有实例迁移时先在独立环境恢复备份并验证清单/凭据，再切换代理和节点入口，
不要直接用新模板覆盖原 `.env` 或数据库目录。

## 排障

| 现象 | 检查 |
|---|---|
| 后台 401 | Basic 账号密码、容器是否重建、浏览器缓存 |
| 403 | Nginx 来源/方法限制，或真实 Token/节点 ID 不匹配；查代理日志区分 |
| 502 | 回环后端监听、app/db 健康 |
| 空 POST 401 | 预期无 Token 探测，不证明真实上报认证通过 |
| jq 解析失败 | 先确认响应为 200 和 application/json，401 正文是文本 |
| Agent 日志不存在 | 检查实际安装目录和 cron，不凭空建日志 |
| 进程存在但显示离线 | 看样本是否持续增加，检查中心和节点 NTP 同步 |
| IP 报告陈旧 | 接收端、心跳、报告名和时钟；不关闭 freshness 验证 |
| network login 检测失败 | 可选 lgn 的超时/格式，与 GPU 在线状态分别排查 |

当前 `last_seen` 来自采样时间；只有超过 300 秒的偏差才会归一化为中心时间。
因此几十秒落后可能超过 45 秒离线阈值而导致假离线。使用获准 NTP 源统一校时，
不能通过时区加减 8 小时修正绝对时间。UTC 数据库时间与本地时间显示不同属正常。
