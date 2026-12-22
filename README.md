<div align="center">

<img src="pulse-server/favicon.svg" width="64" height="64" alt="Hop">

# Hop

自托管的 VPS 监控与网络观测面板，同时管理端口转发和代理节点。

[![CI](https://img.shields.io/github/actions/workflow/status/moli721/hop/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/moli721/hop/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/moli721/hop?style=flat-square&color=2563eb)](LICENSE)

**简体中文** · [English](README.en.md)

</div>

![监控首页](.github/assets/monitor.webp)

Hop 基于 [kukumi1/pulse-observatory](https://github.com/kukumi1/pulse-observatory)（心率跳动，Apache-2.0）修改，功能跟随原项目 v1.3.3。改动集中在界面和使用方式，监控、测速、转发这些核心功能和原项目一致。

## 和原项目的区别

- **新的名字和图标。**
- **前台和后台按同一套设计重做。** 浅灰底、白卡片；选中的东西是黑色（深色模式下是白色），绿色只表示在线，出问题才用橙色和红色。浅色、深色两种模式都有。
- **监控页是首页。** 顶部四张卡片看总体情况，点「累计流量」「每月费用」能看到每台机器的明细。
- **前台和后台用同一个地址。** 后台在 `/admin`，前台右上角的箭头就是入口；退出后台回到前台。
- **国际延迟可以按机器单独开关。**
- **默认检测频率更低，省流量。** 机器默认每 3 秒上报一次（和 Komari 一样，后台可调）；自动测速和 IP 质量每周一次，BGP 每天一次，性能跑分只在机器接入时跑一次，之后手动触发。
- **「转发与节点」几页换成了同样的样子。** 这几页来自原作者的另一个程序 [FluxLite](https://github.com/kukumi1/fluxlite)，源码已经合进本仓库，页面由 Hop 直接修改，打包时一起装进容器。
- **有自己的镜像，构建不依赖原作者。** 镜像由本仓库自动构建；FluxLite 也从仓库里的源码（`fluxlite/` 目录，v0.32.1）构建，不再下载原作者发布的镜像。

## 界面预览

截图里是本地演示数据。

| 探针：机器分布和在线状态 | 单台机器：延迟、测速、路由等 |
| :---: | :---: |
| ![探针](.github/assets/probe.webp) | ![单台机器详情](.github/assets/node.webp) |
| **机器对比（深色模式）** | **管理后台（深色模式）** |
| ![机器对比](.github/assets/compare.webp) | ![管理后台](.github/assets/admin.webp) |

## 安装

Hop 有自己的 Docker 镜像 `ghcr.io/moli721/hop`。需要 Linux（`x86_64` 或 `arm64`）和 Docker（带 Compose）。

```bash
mkdir hop && cd hop
curl -fsSLO https://raw.githubusercontent.com/moli721/hop/main/docker-compose.yml
echo "PULSE_PUBLIC_URL=https://hop.example.com" > .env
docker compose pull
docker compose up -d
```

`https://hop.example.com` 换成你自己的网址；没有域名时可以不写 `.env`，默认是 `http://127.0.0.1:18080`。面板只监听本机的 18080 端口，对外访问要再配一个反向代理（Caddy、Nginx、1Panel、宝塔都可以），把网址转到 `127.0.0.1:18080`。

第一次启动会自动生成管理员账号 `admin` 和一个随机密码，用这条命令查看：

```bash
docker logs pulse-observatory 2>&1 | grep -A 6 '首次启动已自动生成管理员账号'
```

然后打开 `https://你的网址/admin` 登录，在后台添加机器。

**升级**：

```bash
cd hop
docker compose pull
docker compose up -d
```

数据都在 `pulse-data` 文件夹里，升级不会丢。

> **务必备份主密钥**：`pulse-data/forwarder/master.key` 用来加密机器的 SSH 登录信息和节点密钥。丢了它，这些信息就再也解不开，请另外存一份。

<details>
<summary>环境变量、反向代理、重置密码、从源码构建</summary>

<br>

环境变量写在 `docker-compose.yml` 旁边的 `.env` 文件里，一行一个，改完执行 `docker compose up -d` 生效。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `PULSE_PUBLIC_URL` | `http://127.0.0.1:18080` | 对外的网址，生成机器接入命令时会用到 |
| `PULSE_ADMIN_URL` | 空 | 留空时后台就在同一个网址的 `/admin`。填一个单独的后台网址后，前台不再显示后台入口，后台也只接受从这个网址来的操作；要让公开网址完全打不开后台，还需要在反向代理里拦掉 `/admin`、`/api/admin`、`/fl` |
| `PULSE_ENABLE_FORWARDER` | `true` | 是否开启转发与节点功能；设为 `false` 只保留监控 |
| `PULSE_HOST_BIND` | `127.0.0.1:18080` | 面板在服务器上监听的地址和端口 |
| `PULSE_DB` | `/data/pulse.sqlite3` | 主数据库位置（转发模块的数据库在 `/data/forwarder/fluxlite.db`） |

- **反向代理**：只需要转发 `127.0.0.1:18080` 这一个端口。要打开 WebSocket（`Upgrade` / `Connection` 请求头），并对 `/api/nodes/stream`、`/api/admin/stream`、`/fl/api/events` 关闭缓冲，否则实时数据不会刷新。完整示例见 [deploy/Caddyfile](deploy/Caddyfile) 和[部署与运维手册](docs/OPERATIONS.md)。
- **忘了管理员密码**：

  ```bash
  docker exec -it pulse-observatory docker-entrypoint.sh reset-password
  ```

- **从源码构建镜像**：

  ```bash
  git clone https://github.com/moli721/hop.git
  cd hop
  docker compose up -d --build
  ```

- **不用 Docker 直接运行和测试**（需要 Python 3.11 以上和 Node.js 22 以上）：

  ```bash
  node pulse-server/frontend-live/build-release.cjs
  PULSE_SERVE_PUBLIC_DIR=pulse-server/frontend-live/public python3 pulse-server/server.py
  ```

</details>

## 功能

| 功能 | 说明 |
| --- | --- |
| **实时监控** | 默认每 3 秒刷新 CPU、内存、硬盘和上下行带宽（后台可调 1–60 秒）；监控页有详细、标准、迷你、列表四种排列 |
| **单台机器详情** | 概览、规格、延迟、测速、去回程路由、BGP、IP 质量、性能跑分 |
| **延迟检测** | 全国三网分省延迟、国际延迟（可按机器开关），也能加自己的检测目标 |
| **测速与路由** | 按需选省份做三网测速；去回程逐跳追踪，识别 CN2 GIA、9929、CMIN2 等线路 |
| **流量与费用** | 每天的上下行流量都记账，可设每月额度；汇总每台机器的月费，外币按汇率折成人民币 |
| **机器对比与组网** | 最多 5 台机器并排比较配置、负载和延迟；组网页把几台机器串起来，算出整条线路的延迟 |
| **端口转发** | 多跳 TCP / UDP 转发（基于 Realm），支持 NAT 机器和 IPv6 |
| **代理节点与订阅** | 8 种协议的 sing-box 节点，一键生成常见客户端的订阅链接，带流量审计 |
| **网页 SSH** | 在浏览器里登录机器终端，可以设二次密码 |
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

下面这些文档沿用原项目，功能说明适用于 Hop；里面的安装命令和截图是原项目的。

| 文档 | 内容 |
| --- | --- |
| [部署与运维手册](docs/OPERATIONS.md) | 反向代理、接入机器、端口池、MCP 配置、备份与升级 |
| [探针与网络观测](docs/OBSERVATIONS.md) | 各个页面、单机详情、延迟任务、路由追踪、流量账本 |
| [端口转发与网页终端](docs/FORWARDER.md) | 多跳转发、NAT 端口分配、流量审计、网页 SSH |
| [代理节点与订阅](docs/SINGBOX.md) | 8 种协议、IPv6 与 NAT 入口、批量操作、订阅格式 |
| [告警与 Telegram](docs/ALERTS.md) | 告警类型、Webhook、Telegram 机器人 |
| [架构说明](docs/ARCHITECTURE.md) | 程序结构和主要设计取舍 |

## 许可与致谢

- Hop 基于 [kukumi1/pulse-observatory](https://github.com/kukumi1/pulse-observatory) 修改，按 [Apache-2.0](LICENSE) 协议开源。改了哪些地方见上面的「和原项目的区别」和提交记录。
- 转发引擎来自同一作者的 [FluxLite](https://github.com/kukumi1/fluxlite)（Apache-2.0），源码放在 [fluxlite/](fluxlite) 目录，基于 v0.32.1；Hop 改过其中的网页（`fluxlite/web`）和代理节点的额度、清零流量处理（`fluxlite/internal`），其余没有改。地图和旗帜素材来自 [Natural Earth](https://www.naturalearthdata.com/about/terms-of-use/)、[DataV GeoAtlas](https://datav.aliyun.com/portal/school/atlas/area_selector) 和 [Flagcdn](https://flagcdn.com/)。部分布局参考了 [Komari](https://github.com/komari-monitor/komari) 和 [PickMyVPS](https://www.pickmyvps.com/)，没有使用它们的代码。
- 仅供个人学习、服务器观测和合法的网络运维使用，请遵守当地法律法规。
