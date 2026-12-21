# 部署与运维手册

在 Linux 服务器（`x86_64` 或 `arm64`）上部署 Hop 面板，完成首次登录后即可接入受控节点。默认开箱同时启用**实时探针**与**内置转发 / 节点引擎**。

## 部署

Hop 只提供 Docker 镜像 `ghcr.io/moli721/hop`（`x86_64` / `arm64`）。一个容器里包含面板、前台和转发引擎，以普通用户 `UID 10001` 运行，不需要 `--privileged` 或 `NET_ADMIN`。

```bash
mkdir hop && cd hop
curl -fsSLO https://raw.githubusercontent.com/moli721/hop/main/docker-compose.yml
echo "PULSE_PUBLIC_URL=https://hop.example.com" > .env
docker compose pull
docker compose up -d

# 查看首次启动自动生成的管理员密码
docker logs pulse-observatory 2>&1 | grep -A 6 '首次启动已自动生成管理员账号'
```

前后台用两个域名时，在 `.env` 里再加一行 `PULSE_ADMIN_URL=https://hop-admin.example.com`，然后执行 `docker compose up -d`。

升级：

```bash
docker compose pull
docker compose up -d
```

### 核心环境变量

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PULSE_PUBLIC_URL` | `http://127.0.0.1:18080` | 公开前台外部访问地址，用于生成探针接入命令 |
| `PULSE_ADMIN_URL` | 空（同域 `/admin`） | 独立管理后台地址，配置后启用前后台双域名隔离 |
| `PULSE_ENABLE_FORWARDER` | `true` | 是否启用内置转发与节点引擎，设为 `false` 为纯探针 |
| `PULSE_HOST_BIND` | `127.0.0.1:18080` | 面板在服务器上监听的地址和端口 |
| `PULSE_DB` | `/data/pulse.sqlite3` | 探针 SQLite 主数据库路径 |
| `PULSE_FORWARDER_DATA_DIR` | `/data/forwarder` | 转发引擎数据与主密钥目录（含 `fluxlite.db`、`master.key`） |

## 反向代理要点

使用宝塔、1Panel、Nginx 反代本机 `127.0.0.1:18080` 时，只需反代这一个端口，并开启 **WebSocket 升级头** 与 **流式接口零缓冲**：

```nginx
location / {
    proxy_pass http://127.0.0.1:18080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection $http_connection;
    proxy_read_timeout 3600s;
}

# 关闭 SSE 缓冲，保障 1 秒级实时带宽与事件推送
location ~ ^/(api/nodes/stream|api/admin/stream|fl/api/events)$ {
    proxy_pass http://127.0.0.1:18080;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_buffering off;
    proxy_cache off;
    proxy_read_timeout 3600s;
}
```

> 缺少 `Upgrade` / `Connection` 会导致 Web SSH 终端无法建连；未关闭流式接口缓冲会导致大屏实时网速几秒才跳动一次。

## 单一机器底座与端口池

进入管理后台 **「工作空间 → 机器 → ＋ 新增机器」**，每台 VPS 只需接入一次，即可同时使用实时探针、端口转发、代理节点与 Web SSH 终端。

![统一管理控制台概览](/screenshots/admin-console.webp)

### 三种接入方式

1. **全能单行命令（推荐）**：填写机器名称，复制生成的单行命令到目标 VPS 以 `root` 运行，一次完成 SSH 免密授权、Realm 转发内核与 `pulse-agent` 探针安装。
2. **SSH 免登远程部署**：填入目标 IP、SSH 端口与密码或私钥（支持选一台已接入机器作为 **ProxyJump 跳板**），由面板远程自动部署。
3. **存量探针一键开启转发**：对早期仅安装了探针的在线机器，点击机器列表中的 **`＋ 开启转发`**，在线探针会在后台全自动安装激活转发并接入「SSH 终端」，无需手动复制命令或填写 SSH 密码。

### 端口池说明

- 默认自动分配范围为 **`10000-65535`**，会同时避开面板已用端口、机器 `ss` 监听端口以及 `iptables` NAT 表中被 `DNAT / REDIRECT` 占用的隐藏端口。
- **NAT 共享 IP 机器**：务必将端口池起止范围改为商家实际映射给你的端口段（如 `20100-20199`），避免分配到未映射端口导致外部连不通。

## IPv6 入口与 NAT 映射

在「转发链路 → IPv6 转发」中可建立客户端走 IPv6 入站、落地走 IPv4 的跨栈中转链路：

- **原生公网 IPv6 机器**：支持首跳以 `ipv6_only` 纯单栈监听 `[::]:端口`，后续中转跳无需具备 IPv6。
- **服务商映射型 IPv6（NAT 机）**：在机器「编辑 → 转发连接与端口池 → **IPv6 入口地址**」填入商家提供的公网 IPv6 地址，面板会自动在容器内按 IPv4 监听映射端口，对外展示公网 IPv6 入口。

## 账号与站点品牌

- **密码联动**：修改后台管理员密码（长度 ≥ 12 位）时，会自动同步更新 Web SSH 终端的二次解锁密码。
- **命令行重置密码**：
  - `docker exec -it pulse-observatory docker-entrypoint.sh reset-password`
- **品牌与首页展牌**：在 **「个人中心 → 站点品牌与首页展牌」** 可随时修改公开站名称、隐藏或自定义首页插画展牌文案，保存即生效。

## MCP 智能接入

进入 **「个人中心 → MCP 智能接入」** 签发 `pmcp_` 密钥，即可让 **Antigravity、Claude Code、Codex、Cursor** 查询线路数据、编排转发或受控执行节点诊断命令。

| 权限开关 | 允许的操作范围 |
| --- | --- |
| **只读监控** | 查看集群总览、单机 9 维详情、晚高峰分省延迟、回程路由、流量账本与智能选机推荐 |
| **读写编排** | 额外允许修改机器配额校准、即时触发测速/路由检测、创建/启停/删除转发链路与代理订阅 |
| **允许节点 SSH** | 独立开关（默认关闭）。开启后方可通过 `pulse_ssh_exec` 执行非交互排障命令，内置高危命令拦截护栏并全程记入安全审计 |

- **远程 HTTP 直连（推荐）**：地址为 `https://管理域名/api/admin/mcp`（单端口环境同享 `/api/mcp`）。在双域名隔离下，公开站域名访问 MCP 路径直接返回 `404`。
- **本地 `stdio` 桥接**：可在面板一键下载零依赖单文件 `pulse_mcp_stdio.py`，仅需本机 Python 3 标准库即可接入。

## 双库无锁热备与恢复

### 必须离线备份的核心文件

| 部署方式 | 核心文件路径 | 说明 |
| --- | --- | --- |
| **Docker** | `pulse-data/forwarder/master.key`<br>`pulse-data/pulse.sqlite3`<br>`pulse-data/forwarder/fluxlite.db` | **`master.key` 是解密所有 SSH 凭据与节点密钥的唯一主密钥，务必离线另存一份** |
| **宿主机** | `/etc/pulse-observatory/forwarder-master.key`<br>`/var/lib/pulse-observatory/pulse.sqlite3`<br>`/var/lib/pulse-observatory/forwarder/fluxlite.db` | 主密钥与数据库切勿仅存放在同一台机器上 |

### 自动与手动备份

在 **「告警与备份 → 数据备份与配置导出」** 开启自动备份后，系统按周期对探针主库与转发子库成对创建无锁压缩快照（`.sqlite3.gz`）并按保留份数自动轮转；也可随时手动下载数据库快照或脱敏 JSON 配置包。

## 平滑升级与节点下线

- **升级面板**：执行 `docker compose pull && docker compose up -d`。升级面板不会中断受控机上正在运行的转发与代理连接。
- **彻底下线节点**：先删除该机关联的转发链路与订阅节点，再在「机器」列表删除记录（失联机器支持免连秒删）。若机器仍在线且需卸载受控组件，在目标机执行：
  ```bash
  curl -fsSL https://你的管理域名/uninstall-agent.sh | sudo sh
  curl -fsSL https://你的管理域名/fl/uninstall.sh | sudo sh
  ```

## 故障排查

- **升级后未显示左侧「转发与节点」菜单**：拉取最新镜像重启容器，并确认未设置 `PULSE_ENABLE_FORWARDER=false`。
- **实时带宽几秒才跳一次**：按上方 Nginx 配置对 `/api/nodes/stream` 设置 `proxy_buffering off;`。
- **Web SSH 终端连不上**：检查反向代理是否透传了 `Upgrade`、`Connection` 与原始 `Host` 头。
- **IPv6 链路提示端口被占用**：在目标机执行 `ss -tlnp | grep <端口>` 检查占用进程，更换空闲端口保存即可。
