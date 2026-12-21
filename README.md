<div align="center">

# Hop

> 基于 [kukumi1/pulse-observatory](https://github.com/kukumi1/pulse-observatory)（Apache 2.0 许可）修改：换了名字和图标，重做了公开页面的界面。下文的安装命令、徽章和文档链接仍指向原项目。

自托管 VPS 实时监控、网络质量观测、多跳端口转发与节点订阅面板。<br>
一条命令部署，机器添加一次即可同时打通实时探针、Realm 转发、sing-box 节点、Web SSH 与 AI 运维。

[![Release](https://img.shields.io/github/v/release/kukumi1/pulse-observatory?style=flat-square&color=111827)](https://github.com/kukumi1/pulse-observatory/releases)
[![CI](https://img.shields.io/github/actions/workflow/status/kukumi1/pulse-observatory/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/kukumi1/pulse-observatory/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/kukumi1/pulse-observatory?style=flat-square&color=2563eb)](LICENSE)
[![Engine](https://img.shields.io/badge/Engine-Python%20Stdlib%20%2B%20Go-3776ab?style=flat-square&logo=python&logoColor=white)](https://kukumi1.github.io/pulse-observatory/ARCHITECTURE)
[![Docker](https://img.shields.io/badge/GHCR-amd64%20%7C%20arm64-0f7a5a?style=flat-square&logo=docker&logoColor=white)](https://github.com/kukumi1/pulse-observatory/pkgs/container/pulse-observatory)

**简体中文** · [English](README.en.md)

[使用文档](https://kukumi1.github.io/pulse-observatory/) · [快速安装](#-快速安装) · [功能一览](#-功能一览) · [界面预览](#-界面预览) · [AI 运维 (MCP)](#-ai-运维-mcp) · [文档目录](#-文档目录) · [下载发布](https://github.com/kukumi1/pulse-observatory/releases)

</div>

![心率跳动 · 3D 地球大屏与实时节点总览](docs/public/screenshots/home-overview.webp)

## 🚀 快速安装

默认开箱即为**探针 + 转发与节点全功能合一版**，支持 Linux（`x86_64` / `arm64`）宿主机一键脚本或单容器 Docker 部署。

### 方式一：Linux 单行脚本部署

```bash
# 1. 仅监听本机 127.0.0.1:18080（适合已有 Nginx / 1Panel / 宝塔 / Cloudflare Tunnel 反代）
curl -fsSL https://raw.githubusercontent.com/kukumi1/pulse-observatory/main/install.sh | sudo sh

# 2. 单域名自动 HTTPS（自动配置 Caddy，公开首页 / ，管理后台 /admin）
curl -fsSL https://raw.githubusercontent.com/kukumi1/pulse-observatory/main/install.sh | sudo sh -s -- \
  --domain pulse.example.com

# 3. 生产推荐：公开前台与管理后台双域名隔离（公开站访问后台路径直接返回 404）
curl -fsSL https://raw.githubusercontent.com/kukumi1/pulse-observatory/main/install.sh | sudo sh -s -- \
  --domain pulse.example.com \
  --admin-domain pulse-admin.example.com
```

安装完成后终端会输出初始账号 `admin` 与 **16 位随机密码**，进入后台即可接入机器，详细步骤见[部署与运维手册](https://kukumi1.github.io/pulse-observatory/OPERATIONS)。重跑同一条命令即可自动在线备份数据库并无损升级；若仅需纯探针功能，附加 `--without-forwarder` 即可。

### 方式二：Docker / Docker Compose 部署

官方镜像 `ghcr.io/kukumi1/pulse-observatory:latest` 单容器已内置全部组件，无需特权模式：

```bash
docker run -d --name pulse-observatory --restart unless-stopped \
  -p 127.0.0.1:18080:8080 \
  -e PULSE_PUBLIC_URL=https://pulse.example.com \
  -v "$(pwd)/pulse-data:/data" \
  ghcr.io/kukumi1/pulse-observatory:latest

# 查看首次启动自动生成的管理员密码
docker logs pulse-observatory | grep -A 6 '首次启动已自动生成管理员账号'
```

使用 [`docker-compose.yml`](docker-compose.yml) 启动与升级：

```bash
curl -fsSLO https://raw.githubusercontent.com/kukumi1/pulse-observatory/main/docker-compose.yml
PULSE_PUBLIC_URL=https://pulse.example.com docker compose up -d

# 升级面板
docker compose pull && docker compose up -d
```

> **主密钥备份**：首次启动会自动生成 `pulse-data/forwarder/master.key`（宿主机位于 `/etc/pulse-observatory/forwarder-master.key`）用于加密机器 SSH 凭据与节点密钥，请务必离线备份一份。

<details>
<summary>环境变量、反向代理、密码重置与源码运行</summary>

<br>

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PULSE_PUBLIC_URL` | `http://127.0.0.1:18080` | 公开前台外部 HTTPS 地址（用于生成探针接入命令） |
| `PULSE_ADMIN_URL` | 空（同域 `/admin`） | 独立管理后台 HTTPS 域名（配置后启用双域名物理隔离） |
| `PULSE_ENABLE_FORWARDER` | `true` | 是否开启内置转发与节点功能；设为 `false` 为纯探针模式 |
| `PULSE_HOST_BIND` | `127.0.0.1:18080` | `docker-compose.yml` 映射到宿主机的监听地址与端口 |
| `PULSE_DB` | `/data/pulse.sqlite3` | 探针主数据库路径（转发库默认位于 `/data/forwarder/fluxlite.db`） |

- **反向代理要点**：仅需反代 `127.0.0.1:18080` 一个端口，开启 WebSocket 头（`Upgrade` / `Connection`）并对 `/api/nodes/stream`、`/api/admin/stream`、`/fl/api/events` 设置 `proxy_buffering off;`。完整配置见[反向代理要点](https://kukumi1.github.io/pulse-observatory/OPERATIONS#反向代理要点)。
- **重置管理员密码**：宿主机执行 `sudo sh install.sh --reset-password`；Docker 执行 `docker exec -it pulse-observatory reset-password`。
- **源码运行与测试**（需 Python `3.11+` 标准库与 Node.js `22+`）：
  ```bash
  node pulse-server/frontend-live/build-release.cjs
  PULSE_SERVE_PUBLIC_DIR=pulse-server/frontend-live/public python3 pulse-server/server.py
  ```

</details>

## ✨ 功能一览

| 功能 | 说明 |
| --- | --- |
| **实时监控与大屏** | 1 秒级 SSE 刷新 CPU、内存、磁盘与实时带宽；提供 3D 地球卡片、Komari 四档矩阵、多机对比与组网计算器 |
| **单机 9 维详情** | 涵盖概览、硬件规格、延迟走势、三网测速、国际延迟、去回程路由、BGP / RPKI、IP 质量解锁与性能跑分 |
| **三网与自定义延迟** | 默认零检测；支持最快 5 秒自定义探测，以及全国三网重点省 5 秒高频监测 + 其余省份 60 秒静默兜底 |
| **国际延迟与测速** | 内置全球 61 个 AWS / CDN / Telegram 锚点一键总开关；按需勾选省份定时或预约运行单线程三网测速 |
| **去回程路由追踪** | 全国 31 省三网双栈去回程逐跳检测，自动识别 `CN2 GIA`、`9929`、`CMIN2` 等线路等级并在劣化跳变时告警 |
| **流量账本与熔断** | 永久记录每日上下行流量，支持三种计费口径与本周期已用流量手动校准，达到限额自动熔断高耗流测速 |
| **单一机器底座** | 机器添加一次即可打通探针、转发与终端；已装探针的在线机器点击「开启转发」即可后台全自动激活 |
| **Realm 多跳转发** | 支持 TCP / UDP 任意跳数串联、NAT 三源端口池避让、IPv6 单栈/映射入口、末跳抓包验证与 5 分钟漂移自愈 |
| **sing-box 代理节点** | 8 种主流协议每节点独立系统用户隔离，原生支持 IPv4 / IPv6 / 双栈与 NAT 映射，支持批量续期、调额与删除 |
| **订阅与流量审计** | 一键生成 Clash / Mihomo、v2rayN、Shadowrocket、Loon、QX 订阅；3 秒内存审计连接日志与离线 IP 归属地 |
| **Web SSH 与 TG 管理** | 浏览器终端支持二次密码/TOTP 解锁、ProxyJump 跳板与快捷命令；支持 Telegram 告警、中文交互 Bot 与 Mini App |
| **AI 运维 (MCP)** | 原生内置远程 HTTP 与本地 `stdio` MCP Server，直连 Claude、Codex、Cursor、Antigravity 智能选机、编排转发与受控 SSH 排障 |

探针主核与被控 Agent 基于 Python 3.11+ 标准库构建（零第三方 `pip` 依赖），内置转发引擎采用 Go 静态二进制与静态 `musl` 版 Realm。受控机器上的转发与代理服务均作为系统原生守护进程独立运行，面板重启或升级不会中断已有连接；公开前台接口零真实 IP、零到期时间暴露。

## 🖼️ 界面预览

| Komari 监控矩阵（深色主题 · 实时三网脉冲） | 单机 9 维详情（全国分省延迟热力图与 24h 曲线） |
| :---: | :---: |
| ![Komari 监控矩阵](docs/public/screenshots/komari-matrix.webp) | ![分省延迟热力图与走势](docs/public/screenshots/node-latency-map.webp) |
| **三网去回程路由追踪（CN2 GIA / 9929 / CMIN2）** | **一体化管理控制台（探针 + 转发 + 节点 + 终端）** |
| ![三网去回程路由追踪](docs/public/screenshots/node-route-trace.webp) | ![一体化管理控制台](docs/public/screenshots/admin-console.webp) |

## 🤖 AI 运维 (MCP)

在管理后台 **「个人中心 → MCP 智能接入」** 签发 `pmcp_` 密钥，即可让 **Antigravity、Claude Code、Codex、Cursor** 直接查询面板线路质量、编排转发链路或登录节点排障：

```bash
claude mcp add --transport http pulse-observatory "https://admin.example.com/api/admin/mcp" \
  --header "Authorization: Bearer pmcp_your_secret_token_here"
```

面板内同时提供四大客户端的一键复制配置与零依赖 `pulse_mcp_stdio.py` 本地桥接脚本。每把密钥可独立切换 **`只读监控` / `读写编排`** 权限与独立的 **`允许节点 SSH`** 开关，节点命令执行内置高危拦截护栏与全程审计日志。

## 📚 文档目录

完整安装配置、功能说明与故障排查请查阅 **[心率跳动使用文档](https://kukumi1.github.io/pulse-observatory/)**：

| 文档 | 内容说明 |
| --- | --- |
| **[部署与运维手册](https://kukumi1.github.io/pulse-observatory/OPERATIONS)** | 宿主机与 Docker 安装、Nginx / 1Panel / 宝塔反代、接入机器、端口池、MCP 配置、双库热备与平滑升级 |
| **[探针视图与网络观测](https://kukumi1.github.io/pulse-observatory/OBSERVATIONS)** | 四大公开视图、单机 9 维详情、延迟任务管控、路由追踪与质量检测、永久流量账本校准与超额熔断 |
| **[Realm 多跳转发与 Web 终端](https://kukumi1.github.io/pulse-observatory/FORWARDER)** | 多跳链路编排、NAT 三源端口自动分配、末跳抓包验证、实时内存流量审计与 Web SSH 终端 |
| **[sing-box 节点与客户端订阅](https://kukumi1.github.io/pulse-observatory/SINGBOX)** | 8 协议独立隔离节点、IPv6 / 双栈与 NAT 入口、批量选择运维、外部节点无损接管与 5 格式订阅 |
| **[告警中心与 Telegram 管理](https://kukumi1.github.io/pulse-observatory/ALERTS)** | 6 类探针被动告警、HMAC Webhook、转发通知一键同步、Telegram 中文 Bot 与 Mini App 面板 |
| **[架构说明](https://kukumi1.github.io/pulse-observatory/ARCHITECTURE)** | 双核协同架构、单端口透明代理、前后台双域隔离、核心工程设计决策与 SQLite 双库模型 |
| **[路线图与限制](https://kukumi1.github.io/pulse-observatory/ROADMAP)** | 设计取舍、已知运行边界与后续版本规划 |

## 📄 许可与说明

- 内置转发引擎源自同作者开源项目 [FluxLite](https://github.com/kukumi1/fluxlite)（Apache-2.0）；地图与旗帜素材源自 [Natural Earth](https://www.naturalearthdata.com/about/terms-of-use/)、[DataV GeoAtlas](https://datav.aliyun.com/portal/school/atlas/area_selector) 与 [Flagcdn](https://flagcdn.com/)；部分大屏布局灵感参考 [PickMyVPS](https://www.pickmyvps.com/) 与 [Komari](https://github.com/komari-monitor/komari)（未引入其代码）。
- 本项目基于 [Apache-2.0](LICENSE) 协议开源，仅供个人学习、服务器性能观测与合法网络运维研究使用，使用者应自行遵守所在地法律法规并承担使用风险。
