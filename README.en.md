<div align="center">

<img src="pulse-server/favicon.svg" width="64" height="64" alt="Hop">

# Hop

A self-hosted VPS monitoring and network observation panel that also manages port forwarding and proxy nodes.

[![CI](https://img.shields.io/github/actions/workflow/status/moli721/hop/ci.yml?branch=main&style=flat-square&label=CI)](https://github.com/moli721/hop/actions/workflows/ci.yml)
[![License](https://img.shields.io/github/license/moli721/hop?style=flat-square&color=2563eb)](LICENSE)

[简体中文](README.md) · **English**

</div>

![Monitor home page](.github/assets/monitor.webp)

Hop is a modified version of [kukumi1/pulse-observatory](https://github.com/kukumi1/pulse-observatory) (Apache-2.0) and follows its features as of v1.3.3. The changes are in the interface and how it is used; monitoring, speed tests and forwarding work as in the original project. The interface is in Chinese.

## What is different from the original

- **A new name and icon.**
- **The public pages and the admin share one redesigned look.** Light grey background and white cards; the chosen item is black (white in dark mode), green only means online, and orange and red appear only for problems. Light and dark modes are both included.
- **The monitor page is the home page.** Four cards at the top give the overall picture; open "累计流量" (total traffic) or "每月费用" (monthly cost) to see each machine.
- **The public pages and the admin live at one address.** The admin is at `/admin`, reached through the arrow at the top right of the public pages; signing out returns to them.
- **International latency can be switched on per machine.**
- **Lighter default schedule.** Machines report every 3 seconds by default (like Komari, adjustable in the admin); automatic speed tests and IP quality checks run weekly, BGP daily, and the benchmark runs once when a machine joins and afterwards only on request.
- **The forwarding and node pages share the same look.** They come from [FluxLite](https://github.com/kukumi1/fluxlite), another program by the original author, whose source is now part of this repository. Hop changes the pages directly and packs them into the same container.
- **Its own image, built without the original author's releases.** The image is built by this repository; FluxLite is also built from the source in `fluxlite/` (v0.32.1) instead of the original author's image.

## Screenshots

The screenshots use local demo data.

| Probe: where machines are and which are online | One machine: latency, speed tests, routes and more |
| :---: | :---: |
| ![Probe](.github/assets/probe.webp) | ![Machine detail](.github/assets/node.webp) |
| **Machine comparison (dark mode)** | **Admin (dark mode)** |
| ![Machine comparison](.github/assets/compare.webp) | ![Admin](.github/assets/admin.webp) |

## Install

Hop has its own Docker image, `ghcr.io/moli721/hop`. You need Linux (`x86_64` or `arm64`) and Docker with Compose.

```bash
mkdir hop && cd hop
curl -fsSLO https://raw.githubusercontent.com/moli721/hop/main/docker-compose.yml
echo "PULSE_PUBLIC_URL=https://hop.example.com" > .env
docker compose pull
docker compose up -d
```

Replace `https://hop.example.com` with your own address; without a domain you can skip `.env`, and it defaults to `http://127.0.0.1:18080`. The panel listens only on port 18080 of the server itself, so put a reverse proxy (Caddy, Nginx, 1Panel, BT Panel) in front of it that sends your address to `127.0.0.1:18080`.

The first start creates the admin account `admin` with a random password. To see it:

```bash
docker logs pulse-observatory 2>&1 | grep -A 6 '首次启动已自动生成管理员账号'
```

Then open `https://your-address/admin`, sign in and add your machines.

**Upgrade**:

```bash
cd hop
docker compose pull
docker compose up -d
```

All data is in the `pulse-data` folder and survives upgrades.

> **Back up the master key**: `pulse-data/forwarder/master.key` encrypts the machines' SSH login details and node keys. Without it they cannot be decrypted again, so keep a copy somewhere else.

<details>
<summary>Environment variables, reverse proxy, password reset, building from source</summary>

<br>

Put environment variables in the `.env` file next to `docker-compose.yml`, one per line, then run `docker compose up -d`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `PULSE_PUBLIC_URL` | `http://127.0.0.1:18080` | The public address, used in the commands that connect machines |
| `PULSE_ADMIN_URL` | empty | Empty keeps the admin at `/admin` on the same address. With a separate admin address, the public pages no longer show the way in and the admin accepts actions only from that address; to make the public address refuse the admin completely, also block `/admin`, `/api/admin` and `/fl` in your reverse proxy |
| `PULSE_ENABLE_FORWARDER` | `true` | Turns forwarding and nodes on; `false` keeps monitoring only |
| `PULSE_HOST_BIND` | `127.0.0.1:18080` | The address and port the panel listens on |
| `PULSE_DB` | `/data/pulse.sqlite3` | The main database (the forwarding database is `/data/forwarder/fluxlite.db`) |

- **Reverse proxy**: forward the single port `127.0.0.1:18080`. Allow WebSocket (`Upgrade` / `Connection` headers) and turn off buffering for `/api/nodes/stream`, `/api/admin/stream` and `/fl/api/events`, or live data will not update. See [deploy/Caddyfile](deploy/Caddyfile) and the [operations guide](docs/OPERATIONS.md) for full examples.
- **Forgot the admin password**:

  ```bash
  docker exec -it pulse-observatory docker-entrypoint.sh reset-password
  ```

- **Build the image from source**:

  ```bash
  git clone https://github.com/moli721/hop.git
  cd hop
  docker compose up -d --build
  ```

- **Run and test without Docker** (Python 3.11+ and Node.js 22+):

  ```bash
  node pulse-server/frontend-live/build-release.cjs
  PULSE_SERVE_PUBLIC_DIR=pulse-server/frontend-live/public python3 pulse-server/server.py
  ```

</details>

## Features

| Feature | What it does |
| --- | --- |
| **Live monitoring** | CPU, memory, disk and upload/download refreshed every 3 seconds by default (adjustable from 1 to 60 seconds in the admin); the monitor page has detailed, standard, mini and list layouts |
| **Machine detail** | Overview, specs, latency, speed tests, outbound and return routes, BGP, IP quality, benchmarks |
| **Latency checks** | Latency from Chinese provinces on all three carriers, international latency (per machine), and your own targets |
| **Speed tests and routes** | Carrier speed tests from chosen provinces; hop-by-hop routes in both directions that recognise CN2 GIA, 9929, CMIN2 and similar lines |
| **Traffic and cost** | Daily upload and download totals with a monthly allowance; monthly cost per machine, with foreign prices converted to CNY |
| **Comparison and chaining** | Compare up to 5 machines side by side; the network page chains machines and adds up the latency of the whole path |
| **Port forwarding** | Multi-hop TCP / UDP forwarding (based on Realm), including NAT machines and IPv6 |
| **Proxy nodes and subscriptions** | sing-box nodes in 8 protocols, subscription links for common clients, and a traffic audit |
| **Web SSH** | A browser terminal for your machines, with an optional second password |
| **Alerts** | Sent to Telegram or a webhook when a machine goes offline, nears expiry, has its IP blocked, changes route or runs out of traffic |
| **AI operations (MCP)** | Lets Claude Code, Codex, Cursor and similar tools look up routes, set up forwarding or, when you allow it, sign in to machines to investigate |

Add a machine once and monitoring, forwarding and the terminal all work with it. Forwarding and proxy services run on their own on each machine, so restarting or upgrading the panel does not drop existing connections. The public pages never show a machine's real IP or expiry date.

## AI operations (MCP)

In the admin, open "个人中心 → MCP 智能接入" (profile → MCP access) to create a key starting with `pmcp_`, then add the panel to your AI tool, for example Claude Code:

```bash
claude mcp add --transport http hop "https://hop.example.com/api/admin/mcp" \
  --header "Authorization: Bearer pmcp_your_key"
```

Each key can be read-only or allowed to make changes, and can separately be allowed or denied machine sign-in. Dangerous commands are blocked and every action is recorded in the operation log.

## Documentation

These documents come from the original project and are in Chinese. The features they describe apply to Hop; their install commands and screenshots are the original project's.

| Document | Contents |
| --- | --- |
| [Operations guide](docs/OPERATIONS.md) | Reverse proxy, adding machines, port pools, MCP setup, backups and upgrades |
| [Probe and network observation](docs/OBSERVATIONS.md) | The pages, machine detail, latency tasks, route tracing, traffic records |
| [Port forwarding and web terminal](docs/FORWARDER.md) | Multi-hop forwarding, NAT port allocation, traffic audit, web SSH |
| [Proxy nodes and subscriptions](docs/SINGBOX.md) | 8 protocols, IPv6 and NAT entry points, bulk actions, subscription formats |
| [Alerts and Telegram](docs/ALERTS.md) | Alert types, webhooks, the Telegram bot |
| [Architecture](docs/ARCHITECTURE.md) | How the programs fit together and the main design choices |

## License and credits

- Hop is a modified version of [kukumi1/pulse-observatory](https://github.com/kukumi1/pulse-observatory), released under [Apache-2.0](LICENSE). What changed is listed above and in the commit history.
- The forwarding engine is [FluxLite](https://github.com/kukumi1/fluxlite) by the same author (Apache-2.0); its source is in [fluxlite/](fluxlite), based on v0.32.1. Hop has modified the web pages (`fluxlite/web`) and how proxy node quotas and usage resets work (`fluxlite/internal`); the rest is unchanged. Map and flag data come from [Natural Earth](https://www.naturalearthdata.com/about/terms-of-use/), [DataV GeoAtlas](https://datav.aliyun.com/portal/school/atlas/area_selector) and [Flagcdn](https://flagcdn.com/). Some layouts were inspired by [Komari](https://github.com/komari-monitor/komari) and [PickMyVPS](https://www.pickmyvps.com/); none of their code is used.
- For personal learning, server observation and lawful network operations only. Follow the laws where you live.
