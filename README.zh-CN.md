# GPU Compute Observer

[English](README.md) · [中文部署运维说明](docs/DEPLOYMENT.zh-CN.md) · [安全说明](SECURITY.md)

面向 Linux NVIDIA GPU 服务器的主动上报式监控系统。普通用户 Agent 采集指标，
FastAPI 中心接收，PostgreSQL 保存历史，中文网页通过 SSE 随新数据自动刷新。
中心不需要 GPU 或 CUDA，正常监控期间不需要 SSH 登录节点。

## 功能

- GPU 利用率、显存、温度、功耗、计算进程及 24 小时曲线。
- CPU、内存、本地持久化磁盘和今天、近 7 天、近 30 天统计。
- 每台独立的上报 Token，网页登录密码，以及可选的 Nginx 双白名单。
- 自定义节点数量、名称、ID 和安装路径，无固定实验室地址或账号。
- 可选接入现有动态 IP 汇报服务；可选只读 `lgn -s` 查询，默认关闭。

这是监控程序，不执行任务调度、占卡、账号管理、校园网登录或网卡重连。
当前网页为中文，中英文文档描述同一套部署流程。

## 环境要求

| 位置 | 要求 |
|---|---|
| 中心 | 推荐 Linux；Python 3.10 以上、Docker Engine、Compose v2 |
| GPU 节点 | Linux、Python 3.10 以上、可用的 NVIDIA 驱动与 nvidia-smi、cron、util-linux、procps |
| 远程分发 | 节点有 SSH；中心安装 Paramiko，仅使用此功能时需要 |
| 对外代理 | 获准的 Nginx/HTTPS 或加密隧道 |

初始化和 Agent 使用普通用户。CLI 优先使用当前可用的 Docker 上下文；Linux 下无访问权限时，
仅容器操作调用本机 `sudo docker`。不要为运行 Agent 给它 sudo 或 docker 组权限。

## 快速部署

在中心执行，初始化前先编辑示例清单，填写自己的节点 ID、名称和预期 GPU 数：

```bash
git clone https://github.com/sui1999/GPU-Compute-Observer.git
cd GPU-Compute-Observer
nano examples/servers.json
python3 manage.py init
python3 manage.py up
```

`init` 会询问节点可以访问的中心入口，例如 `https://monitor.example.org`，以及新的网页登录密码。
随后自动生成数据库密码、每台独立随机 Token 和本地配置，没有预置默认口令。
ID 必须唯一且不能为 `all`；网页节点筛选自动跟随清单，不用修改前端代码。

默认只监听 **`127.0.0.1:12780`**，在中心本机检查：

```bash
curl -f http://127.0.0.1:12780/healthz
python3 manage.py status
```

本机体验可以将入口填写为 `http://127.0.0.1:12780`，并在同一机器运行 Agent。
跨服务器使用前，应先配置节点可达的代理入口或经批准的监听方式。
`--endpoint` 只决定 Agent 上报地址，不会自动开放监听。
参阅[代理和白名单](docs/DEPLOYMENT.zh-CN.md#代理和白名单)。

管理员也可以建立 SSH 隧道私下查看网页：

```bash
ssh -L 12780:127.0.0.1:12780 administrator@center.example.org
```

浏览器打开 `http://127.0.0.1:12780/`，输入初始化时的账号（默认 `gpu-viewer`）和密码。
这条隧道只服务于建立隧道的客户端，其他 GPU 节点不会因此自动获得上报通路。

### 安装采集端

通过受控 SSH/SFTP 把中心 `runtime/agents/node-1.json` 交给对应节点，
每台只能拿自己的配置。在节点获取同一项目源码，以无 sudo 的普通用户执行：

```bash
python3 manage.py install-agent --config /secure/path/node-1.json
```

默认安装到 `$HOME/gpu-observer`。自定义存储使用
`--directory /your/owned/storage/gpu-observer`，父目录必须事先存在且可写。
安装器启动常驻 Agent 并加入当前用户 cron。cron 每分钟检查一次，Agent 内部正常约每 5 秒上报。

也可以从中心经 SSH 分发：

```bash
python3 -m venv .venv
.venv/bin/pip install -r observer/tools/requirements.txt
.venv/bin/python manage.py deploy --server node-1 \
  --host gpu-node.example.org --user observer \
  --hostname gpu-node-1 --parent /home/observer
```

将示例地址、账号、路径及 `--hostname` 替换为实际值，后者必须匹配目标机 `hostname` 输出。
首次连接时，在目标机核对 SSH 公钥指纹后再接受。可用 `--key /path/to/key` 指定私钥，
或 `--password` 交互输入 SSH 密码，程序不保存 SSH 密码。
远程分发会核验账号非 root、不在常见高权限组、主机名和目录权限。

## 日常命令

```bash
python3 manage.py status     # 查看容器
python3 manage.py logs       # 跟随中心应用日志
python3 manage.py up         # 构建并启动或更新中心
python3 manage.py stop       # 停止，保留数据库和配置
python3 manage.py deploy --help
```

可通过 `manage.py` 绝对路径从任意目录执行。更新前先备份。
`init` 拒绝覆盖已有运行目录，修改密码、补节点或修复现有部署都不应重新初始化。

## 目录说明

```text
manage.py                        统一部署命令
examples/servers.json             通用节点清单样例
examples/nginx/                  代理和独立白名单样例
observer/agent/                  普通用户采集程序与安装器
observer/backend/                后端及镜像构建
observer/frontend/               中文监控网页
observer/tools/                  SSH 分发和动态 IP 解析
observer/tests/                  采集解析及 IP 解析测试
tools/ip_report_client.py        可选 IP 心跳客户端，无重启网络逻辑
tools/check_publication.py       发布前检查 Git 跟踪文件
runtime/                        仅本地：节点清单、Token、配置、数据库
observer/.env                    仅本地：中心凭据和参数
```

原部署的 IP、主机名、个人账号、域名、私密交接文件、日志、密钥、数据和镜像包均不属于公开版。
示例需替换为自己的配置，真实值只保存在被 Git 忽略的本地运行目录。

## 运维与已知限制

详细的白名单配置、密码轮换、备份恢复、新增节点、动态地址和排障见
[中文部署运维说明](docs/DEPLOYMENT.zh-CN.md)。

当前在线状态使用节点采样时间，默认 45 秒阈值。中心和节点都应正确 NTP 同步，
否则即使持续上报也可能出现假离线。历史样本默认保留 30 天。
显存严格大于 50 MB 表示使用中；该判断不代表允许使用或抢占 GPU。
页面显示大于 100 GiB 的持久化磁盘，小容量磁盘仍会被采集。

## 开发验证

```bash
python3 -m unittest discover -s observer/tests -v
python3 -m unittest discover -s tests -p 'test_*.py' -v
python3 tools/check_publication.py
```

GitHub Actions 运行单元测试、构建镜像，并使用真实 PostgreSQL 验证上报和仪表盘。
部署和分享诊断前请阅读 [SECURITY.md](SECURITY.md)，不要提交生成的秘密文件。
