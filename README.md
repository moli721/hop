<div align="center">

<a href="https://hop-panel.vercel.app"><img src=".github/assets/banner.webp" alt="Hop"></a>

# Hop

自托管的 VPS 监控与网络观测面板，同时管理端口转发和代理节点。

[![CI](https://img.shields.io/github/actions/workflow/status/moli721/hop/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/moli721/hop/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/moli721/hop?style=flat-square&color=2563eb)](LICENSE)

[官网](https://hop-panel.vercel.app) · [使用文档](https://hop-panel.vercel.app/guide/what-is-hop) · **简体中文** · [English](README.en.md)

</div>

![监控首页](.github/assets/monitor.webp)

Hop 基于 [kukumi1/pulse-observatory](https://github.com/kukumi1/pulse-observatory)（心率跳动，Apache-2.0）修改，功能跟随原项目 v1.3.3。改动集中在界面和使用方式，监控、测速、转发这些核心功能和原项目一致。

## 和原项目的区别

- **新的名字和图标。**
- **前台和后台按同一套设计重做。** 浅灰底、白卡片；选中的东西是黑色（深色模式下是白色），绿色只表示在线，出问题才用橙色和红色。浅色、深色两种模式都有。
- **监控页是首页，原来的探针页并进了这里。** 顶部四张卡片看总体情况，点「累计流量」「每月费用」能看到每台机器的明细。
- **前台和后台用同一个地址。** 后台在 `/admin`，前台右上角的箭头就是入口；退出后台回到前台。
- **每台机器做哪些检测可以单独选。** 在机器的编辑页和各项检测里都能改，两边是同一份。
- **默认检测频率更低，省流量。** 机器默认每 3 秒上报一次（和 Komari 一样，后台可调）；新接入的机器默认只做三网延迟、路由和 IP 封锁，测速、IP 质量、跑分这些要勾选了才做。
- **「转发与节点」几页换成了同样的样子。** 这部分基于原作者的另一个程序 [FluxLite](https://github.com/kukumi1/fluxlite)，已经完整并进 Hop，共用一次登录、一份机器清单和一个数据库。
- **有自己的镜像，构建不依赖原作者。** 全部从本仓库的源码构建，不下载原作者发布的镜像。

## 界面预览

截图里是本地演示数据。

| 组网：几台机器串起来的延迟 | 单台机器：延迟、测速、路由等 |
| :---: | :---: |
| ![组网](.github/assets/network.webp) | ![单台机器详情](.github/assets/node.webp) |
| **机器对比（深色模式）** | **管理后台（深色模式）** |
| ![机器对比](.github/assets/compare.webp) | ![管理后台](.github/assets/admin.webp) |

## 安装

Hop 有自己的 Docker 镜像 `ghcr.io/moli721/hop`。需要 Linux（`x86_64` 或 `arm64`）和 Docker（带 Compose）。

```bash
mkdir hop && cd hop
curl -fsSLO https://raw.githubusercontent.com/moli721/hop/main/docker-compose.yml
echo "HOP_PUBLIC_URL=https://hop.example.com" > .env
docker compose pull
docker compose up -d
```

`https://hop.example.com` 换成你自己的网址；没有域名时可以不写 `.env`，默认是 `http://127.0.0.1:18080`。面板只监听本机的 18080 端口，对外访问要再配一个反向代理（Caddy、Nginx、1Panel、宝塔都可以），把网址转到 `127.0.0.1:18080`。

第一次启动会自动生成管理员账号 `admin` 和一个随机密码，用这条命令查看：

```bash
docker logs hop 2>&1 | grep -A 6 '首次启动已自动生成管理员账号'
```

然后打开 `https://你的网址/admin` 登录，在后台添加机器。

**升级**：

```bash
cd hop
docker compose pull
docker compose up -d
```

数据都在 `hop-data` 文件夹里，升级不会丢。升级到 3.0 之前要先升到 2.2.0，见[备份与升级](docs/guide/backup-and-upgrade.md)。

> **务必备份主密钥**：`hop-data/forwarder/master.key` 用来加密机器的 SSH 登录信息和节点密钥。丢了它，这些信息就再也解不开，请另外存一份。

<details>
<summary>环境变量、反向代理、重置密码、从源码构建</summary>

<br>

环境变量写在 `docker-compose.yml` 旁边的 `.env` 文件里，一行一个，改完执行 `docker compose up -d` 生效。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `HOP_PUBLIC_URL` | `http://127.0.0.1:18080` | 对外的网址，生成机器接入命令时会用到 |
| `HOP_ADMIN_URL` | 空 | 留空时后台就在同一个网址的 `/admin`。填一个单独的后台网址后，前台不再显示后台入口，后台也只接受从这个网址来的操作；要让公开网址完全打不开后台，还需要在反向代理里拦掉 `/admin` 和 `/api/admin` |
| `HOP_ENABLE_FORWARDER` | `true` | 是否开启转发与节点功能；设为 `false` 只保留监控 |
| `HOP_HOST_BIND` | `127.0.0.1:18080` | 面板在服务器上监听的地址和端口 |

- **反向代理**：只需要转发 `127.0.0.1:18080` 这一个端口。要打开 WebSocket（`Upgrade` / `Connection` 请求头），并对 `/api/nodes/stream`、`/api/admin/stream`、`/api/admin/forwarding/events` 关闭缓冲，否则实时数据不会刷新。完整示例见[域名与反向代理](docs/guide/reverse-proxy.md)。
- **忘了管理员密码**：

  ```bash
  docker exec -it hop hop-entrypoint reset-password
  ```

- **从源码构建镜像**：

  ```bash
  git clone https://github.com/moli721/hop.git
  cd hop
  docker compose up -d --build
  ```

- **不用 Docker 直接运行和测试**（需要 Python 3.11 以上和 Node.js 22 以上）：

  ```bash
  node frontend/site/build.cjs
  cd backend/server
  HOP_SERVE_PUBLIC_DIR=../../frontend/site/public python3 -m hop
  ```

</details>

## 功能

| 功能 | 说明 |
| --- | --- |
| **实时监控** | 默认每 3 秒刷新 CPU、内存、硬盘和上下行带宽（后台可调 1–60 秒）；监控页有详细、标准、迷你、列表四种排列，并标出三网走的线路 |
| **单台机器详情** | 概览、规格、延迟、测速、去回程路由、BGP、IP 质量、性能跑分 |
| **延迟检测** | 全国三网分省延迟、国际延迟（可按机器开关、可选间隔），也能加自己的检测目标 |
| **测速与路由** | 按需选省份做三网测速；去回程逐跳追踪，识别 CN2 GIA、9929、CMIN2 等线路 |
| **流量与费用** | 每天的上下行流量都记账，可设每月额度；汇总每台机器的月费，外币按汇率折成人民币 |
| **机器对比与组网** | 最多 5 台机器并排比较配置、负载和延迟；组网页把几台机器串起来，算出整条线路的延迟 |
| **端口转发** | 多跳 TCP / UDP 转发（基于 Realm），支持 NAT 机器和 IPv6 |
| **代理节点与订阅** | 8 种协议的 sing-box 节点，一键生成常见客户端的订阅链接，带流量审计 |
| **网页 SSH** | 在浏览器里登录机器终端，每次登录后台后要再输一次密码才能用 |
| **告警** | 机器离线、快到期、IP 被封、线路变化、流量超额时，发到 Telegram 或 Webhook |
| **AI 运维（MCP）** | 让 Claude Code、Codex、Cursor 等工具查询线路、编排转发，或在你允许时登录机器排查问题 |

机器添加一次，监控、转发和终端都能用。机器上的转发和代理服务独立运行，面板重启或升级不会打断已有连接。公开页面不会暴露机器的真实 IP 和到期时间。

## AI 运维（MCP）

在后台「个人中心 → MCP 智能接入」生成一把 `pmcp_` 开头的密钥，再把面板加到你的 AI 工具里，例如 Claude Code：

```bash
claude mcp add --transport http hop "https://hop.example.com/api/admin/mcp" \
  --header "Authorization: Bearer pmcp_你的密钥"
```

每把密钥可以单独设成「只读」或「可以修改」，也可以单独决定能不能登录机器。危险命令会被拦下，所有操作都记在操作日志里。

## 文档

在线看：[hop-panel.vercel.app](https://hop-panel.vercel.app/guide/what-is-hop)，可以搜索。国内网络打不开时，直接看下面这些，内容一样。

| 文档 | 内容 |
| --- | --- |
| [安装](docs/guide/install.md) | 安装面板、查看密码、[域名与反向代理](docs/guide/reverse-proxy.md)、[接入机器](docs/guide/add-machine.md) |
| [监控页](docs/guide/monitor.md) | 页面怎么看，以及[延迟](docs/guide/latency.md)、[测速与路由](docs/guide/speed-and-route.md)、[流量与费用](docs/guide/traffic-and-cost.md) |
| [端口转发](docs/guide/port-forwarding.md) | 多跳转发、端口分配、流量审计、[网页终端](docs/guide/web-terminal.md) |
| [代理节点与订阅](docs/guide/proxy-nodes.md) | 8 种协议、批量操作、订阅格式 |
| [告警与 Telegram](docs/guide/alerts.md) | 告警类型、自己的接口、Telegram 机器人 |
| [让 AI 帮忙运维](docs/guide/mcp.md) | 连接 Claude Code、Codex、Cursor |
| [备份与升级](docs/guide/backup-and-upgrade.md) | 备份哪些文件、怎么恢复、怎么升级 |
| [架构说明](docs/guide/architecture.md) | 内部怎么工作、代码放在哪 |

## 代码结构

| 目录 | 内容 |
| --- | --- |
| [backend/server](backend/server) | 后端：接口、数据、告警（Python） |
| [backend/forwarder](backend/forwarder) | 后端的转发模块：登录机器、下发配置、统计流量（Go） |
| [frontend](frontend) | 前端：`site` 是公开前台，`admin` 是后台，`forwarding` 是后台里的转发与节点页面 |
| [agent](agent) | 装在每台机器上的监控程序和安装脚本 |
| [deploy](deploy) | 容器启动脚本、反向代理示例 |
| [docs](docs) | 官网和使用文档 |

## 许可与致谢

- Hop 基于 [kukumi1/pulse-observatory](https://github.com/kukumi1/pulse-observatory) 修改，按 [Apache-2.0](LICENSE) 协议开源。改了哪些地方见上面的「和原项目的区别」和提交记录。
- 转发模块基于同一作者的 [FluxLite](https://github.com/kukumi1/fluxlite) v0.32.1（Apache-2.0），源码在 [backend/forwarder](backend/forwarder) 和 [frontend/forwarding](frontend/forwarding)；Hop 改了名字、网页，以及代理节点的额度、清零流量和订阅。地图和旗帜素材来自 [Natural Earth](https://www.naturalearthdata.com/about/terms-of-use/)、[DataV GeoAtlas](https://datav.aliyun.com/portal/school/atlas/area_selector) 和 [Flagcdn](https://flagcdn.com/)。部分布局参考了 [Komari](https://github.com/komari-monitor/komari) 和 [PickMyVPS](https://www.pickmyvps.com/)，没有使用它们的代码。
- 仅供个人学习、服务器观测和合法的网络运维使用，请遵守当地法律法规。
