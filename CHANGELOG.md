# Changelog

All notable changes to **Hop** and, before 1.4.0, to **Pulse Observatory (心率跳动)**, which Hop is based on, are documented in this file.

## [3.4.0] - 2026-12-25

Usage, quotas and speed limits of proxy nodes, reworked after a comparison with 3x-ui.

### Fixed
- **Speed limits never worked.** The rule they relied on was refused by the kernel. They now use the kernel's own limiter and hold for upload and download, over IPv4 and IPv6, and are put back after a reboot. If a machine cannot limit, the node says why.
- Adding to a quota, clearing usage or editing a node while its traffic was being read could be undone by that reading. Usage is now added up in the database, and every change writes only what it changes.
- Traffic that a forwarding route hands to a node on the same machine was counted twice. So was, for a node, what the machine itself sent to the same port number elsewhere.
- Changing a node's port lost the traffic carried since the last reading.
- A node over its quota could not be renamed.
- Counting rules that were removed, doubled or placed behind an ACCEPT rule are noticed and repaired, without counting anything twice.
- A node that could not be stopped or started because its machine was away, or whose answer got lost, is tried again until it is.
- A node past its expiry could not be edited without extending it.
- Telegram said that a node had been stopped before it was, and did not say why a node could not be opened.

### Changed
- Proxy nodes are read every 5 seconds instead of 20, with one command per machine. A machine that hangs no longer holds up the others.
- A node you close by hand stays closed. Extending it, adding to its quota or a new period starts only nodes that the panel stopped.
- Editing a node no longer restarts it.
- The three ways to count a machine's quota are named after what they count: 「上传 + 下载（双向计费）」, 「上传、下载取较大值」 and 「只算上传（单向计费）」. The numbers are the same as before.
- Forms, Telegram and MCP say that a node's quota is upload and download together.

The counting rules on each machine are replaced once, right after the upgrade. What a node carries during that restart, usually under a minute, is not counted.

## [3.3.1] - 2026-12-23

### Changed
- The IP quality report is back to its earlier form: the dark report sheet, with a switch to the card view. The one-card layout of 3.3.0 is gone.

## [3.3.0] - 2026-12-23

### Changed
- The IP quality report is one card that reads from top to bottom: the verdict first, then streaming, risk, mail and location. The dark report sheet and the switch between the two views are gone.
- The report now shows which mailboxes the machine can reach, how many blocklists did not answer, and which databases place the address in another country.
- The benchmark is at the top of the 「性能」 page, one test at a time, on a 30-day axis. The CPU test is called Sysbench only where Sysbench ran it.
- CPU steal and iowait have a large chart each, with a pale band up to the highest reading.
- Text in the load and benchmark charts keeps its size on a phone.

### Fixed
- An address without any risk score was called 「低风险」. It now says 「暂无评分」.
- Reports from agents older than 2.17 were labelled as imported.

## [3.2.3] - 2026-12-23

### Changed
- The benchmark is called 「性能跑分」 everywhere. The tick, the menu and the result each had a different name.

## [3.2.2] - 2026-12-23

### Fixed
- A NAT machine that joined without its mapped SSH port was shown as ready for forwarding although the panel could not log in to it. The machine list now says 「转发连不上」 and leads to the settings, and the error says which port to fill in.

### Changed
- Saving a new address, SSH port, user or login for a machine connects to it at once and tells the result. It used to take up to five minutes.

## [3.2.1] - 2026-12-23

Agent 2.17.1. Machines update by themselves.

### Fixed
- Some routes to China Mobile were named CMIN2 although they use CMI, and real CMIN2 routers could be shown as CMI. The agent had the address ranges of the two networks mixed up; it uses them where the lookup of a router brings no network. Names already recorded are corrected with the next trace, which may show up as one change of route.

## [3.2.0] - 2026-12-23

Each machine now has one set of ticks for what it checks, and you can change it in two places: in the form of the machine, or on the card of a check. Both show and change the same ticks. Every machine keeps what it did before, except that the speed test, which used to run on all of them, stays on only where IP quality, BGP or the benchmark is on too.

The database is converted at the first start. Version 3.1.1 cannot open it afterwards, so keep a backup if you may want to go back.

### Added
- The machine form lists all eight checks: latency to the three carriers, route tracing, IP blocking, IP quality, BGP, benchmark, speed test and international latency. The last two are marked as using traffic, the benchmark as using the whole machine.
- "检测机器" on the cards of the speed test, IP quality and IP blocking. Until now the speed test ran on every machine and could not be switched off for one of them.
- API: `POST /api/admin/nodes/tests` ticks or unticks one check on several machines.

### Changed
- A new machine starts with the three checks that need little traffic: latency to the three carriers, route tracing and IP blocking. The others are ticked by hand, so that a NAT machine with a small allowance does not use it up. Before, a new machine did IP quality, BGP, the benchmark and the speed test, but no latency and no routes.
- "仅保持在线" switches off everything, also latency, routes and the speed test. "NAT / 省流" keeps the three checks above.
- A click on a machine in "检测机器" is saved at once on every card, and clearing or selecting all of them can be undone.
- "立即全检" and "保存并立即…" run on the ticked machines. "选机 / 定时" is now called "测一次 / 预约"; it also runs a check once on a machine that is not ticked for it.
- API and MCP: `tests_config` of a machine has all eight checks and can be sent in part. The settings of latency, international latency and routes no longer contain `node_ids`; in the route settings `node_ids` now names the machines to run on right away, as it does for the other checks.

## [3.1.1] - 2026-12-23

### Changed
- The load charts over 7 and 30 days are readable again: they draw the average of each hour, or of each four hours, instead of every five-minute reading. The highest value is still there when you point at the curve, and P95 and peak are still worked out from all readings. Pointing at these charts now shows the date as well.
- On Monitor the price sits under the machine's name in every layout; in the detailed one that is next to the system.

## [3.1.0] - 2026-12-23

Which provinces are measured and which are shown now follows one rule: what you tick under "全国三网延迟" is measured and can be chosen on the public pages, and nothing else is. Upgrading needs no extra steps. Provinces that are already ticked start by themselves.

### Added
- "前台默认显示" under "全国三网延迟": with two or more provinces ticked, pick the one the public pages open on. Left on automatic, they show the first three lines as before.

### Changed
- Only the ticked lines are measured. The other provinces used to be measured in the background every 60 seconds as well, which cost traffic nobody asked for. Results from before are kept.
- On the public pages only ticked provinces can be chosen; the others are grey. Compare and the start of a route on Network offer the same provinces, and for each only the carriers ticked for it. Going to a province without the carrier you were looking at shows one it has, and your carrier comes back with the next province that has it.
- A line without numbers says why: waiting for the first result, the machine is offline, it has no public IPv6, or it does not take part.

### Fixed
- Ticking a province did not start measuring it when the province had been switched off in an older version. The public pages then stayed empty without a word. The same switch no longer holds back the provinces chosen for return routes.
- A page that is already open follows a change of the ticked provinces completely, including the buttons.

## [3.0.1] - 2026-12-23

### Fixed
- Using Hop with the keyboard: when live readings refresh the page, the control you are on keeps the focus. Before, the focus went back to the top of the page every few seconds. The same now holds after pressing a button that redraws the page, choosing from a menu, or closing a dialog, in the public pages and in the admin.

## [3.0.0] - 2026-12-23

Forwarding is now simply a part of Hop. It used to be a second program with its own accounts, its own list of machines and its own database.

Upgrade from 2.1.0 or 2.2.0 with the usual two commands. The first start moves everything over and keeps a copy of the old databases in `hop-data/backups`. Older versions have to go to 2.2.0 first; 3.0 refuses to start on them and leaves the data alone. [The upgrade guide](docs/guide/backup-and-upgrade.md) lists what to check afterwards: a reverse proxy with rules for `/fl`, and subscription links that contain `/fl/sub/`, need a small change.

### Changed
- One login, one list of machines and one database for everything. Renaming, sorting or deleting a machine applies everywhere at once.
- The forwarding pages are part of the admin instead of a page inside the page.
- Adding a machine takes one command, whatever you choose in the dialog. Changing the options no longer replaces the command.
- The web terminal is unlocked with your admin password, and open terminals close when you sign out.
- Forwarding messages are sent by the Telegram bot set up under alerts. There is no second bot to connect. Managing forwarding from Telegram is a switch of its own and is off until you turn it on.
- One backup file contains everything except the master key.
- A machine that forwards reports its CPU, memory and disk once, through the monitoring agent. The forwarding part used to collect the same figures again.
- For AI tools, a machine has one number, `node_id`, in every tool.

### Removed
- The separate forwarding account with its own password, two-step verification and recovery, and its login page.
- Linking, unlinking and matching machines between monitoring and forwarding. There is nothing left to match.
- Turning on forwarding through the monitoring agent. The agent has no permission to install programs, so this never worked on a normal installation. Run the command shown or let Hop sign in over SSH.
- Upgrading directly from 1.x, and the settings `HOP_FORWARDER_BRIDGE_URL`, `HOP_FORWARDER_BRIDGE_SECRET`, `HOP_FORWARDER_PUBLIC_URL`, `HOP_FORWARDER_DB`, `HOP_FORWARDER_MASTER_KEY` and `HOP_FORWARDER_MASTER_KEY_FILE`.

### Fixed
- The panel inside Telegram opens and loads its data.
- Saving a settings card that had failed to load no longer replaces the stored settings with blanks.
- Changing a proxy node through an AI tool keeps its speed limit. It used to become eight times as high.
- The traffic a machine had already used before it was added counts once, not again in every billing period.
- A visitor can no longer make up the address that the forwarding log and login limits see.

## [2.2.0] - 2026-12-23

Upgrading needs no extra steps. Update the agent on your machines from the Machines page afterwards: the correction of the traffic count is in the agent.

### Changed
- The Probe page is gone and Monitor does its job. Next to each carrier's latency Monitor now names the line it takes, such as CN2 GIA or CMIN2, and a machine whose address is blocked says so under its name. Old links to the Probe page open Monitor.
- The load charts of a machine open on the last hour with one point a minute, the average of that minute. The longer ranges draw averages too. Point at the processor and network charts to see the highest value of that moment. "Live" shows every reading of the last ten minutes.
- You can choose how often international latency is measured: every 1, 5, 10 or 30 minutes. The default is now 5 minutes instead of 1, which uses about a fifth of the traffic.
- The forwarding service on your machines reports every 30 seconds instead of every 3, and receives its settings only when they change.

### Removed
- With the Probe page: its map, its table with the evening-peak filter, arranging machines by hand, and the settings for the texts at its top.

### Fixed
- Traffic is counted at the machine's real network card only. On a machine running Docker or forwarding, the same data used to be counted two or three times. Totals recorded before the update stay as they are.
- The page for the latency of the three carriers no longer says that provinces you have not picked are measured when they are switched off.

## [2.1.0] - 2026-12-22

The program does the same with nearly a quarter less code. Nothing you use has been removed. Upgrading needs no extra steps, also from 1.4 to 1.7 once you have followed [the 2.0 upgrade guide](docs/guide/backup-and-upgrade.md). Update the agent on your machines from the Machines page afterwards.

### Changed
- Hop uses much less of the server's processor while idle. Checking itself every 15 seconds used to cost more than everything else it did.
- Latency history opens faster, most of all when it was viewed a moment before.
- A new check interval reaches a machine at once instead of after the previous one has run out.
- The agent tries up to three times to send the result of a route trace, benchmark, IP quality, BGP or reachability check. It used to throw the result away after one failed attempt.
- When one website does not answer during an IP quality check, only its own line is missing. The rest of the result is kept.
- The forwarding service no longer has pages of its own when it is opened directly on its internal port. Use Forwarding in Hop, or the Telegram panel.

### Removed
- The setting `HOP_FORWARDER_PROXY_PORT`, which opened a second port for the forwarding pages and was never documented. The main port serves the same addresses.
- The database of the separate forwarding program that existed before Hop 1.4 can no longer be opened directly.

### Fixed
- When many connections arrive at the same moment, for example several visitors opening the page together, they all get through. Some used to be dropped and tried again a second later.
- On a machine without IPv6, the International tab keeps saying so instead of switching to "no data" after a refresh.

## [2.0.0] - 2026-12-22

Upgrading from 1.x takes one extra step. Run [`deploy/upgrade-from-v1.sh`](https://github.com/moli721/hop/blob/v2.2.0/deploy/upgrade-from-v1.sh) as root, first on the server running Hop and then on every other machine that forwards traffic; [the upgrade guide](docs/guide/backup-and-upgrade.md) has the commands. It backs up first and keeps all data, nodes, subscription links and traffic counts. Forwarding and proxy nodes disconnect for a few seconds while it runs.

### Changed
- Everything is called Hop now. The forwarding part is no longer a separate program with its own name: it is Hop's forwarding service, and its services, folders and settings on your machines are named `hop-forwarder`. Settings that started with `PULSE_` or `FLUXLITE_` start with `HOP_`.
- The code is arranged as `backend`, `frontend`, `agent` and `deploy`, and the large files are split by what they do.
- You need to log in once more after upgrading, and the light or dark choice goes back to following your system.
- Tools for AI assistants are named `hop_…` instead of `pulse_…` and `fluxlite_…`. Webhooks are signed in the `X-Hop-Signature` header.

### Added
- Creating the first proxy node on a machine installs sing-box there. It used to fail unless you had installed sing-box yourself.

### Fixed
- A new machine is registered under its own public address. Behind a reverse proxy it could be registered under the panel's internal address, so the panel could not log in to it and creating a node on it failed. If a machine shows an address starting with `172.`, edit it and enter its public address.
- Login records show the visitor's address instead of the panel's internal one, so failed logins from elsewhere no longer count against you.
- When the panel cannot log in to a machine, the message is in Chinese and says which address it tried.

## [1.7.2] - 2026-12-22

### Changed
- The traffic audit log reads as a sentence: who, through which node, when, and what they opened. Well-known sites show their name, addresses that apps use to test latency are marked, and visits by the same person through the same node are listed together. The summary figures above the log are gone.
- Foreign countries are shown in Chinese wherever an IP address is located.

### Fixed
- The selection mark on proxy nodes sits on the edge of the card or row and no longer covers the name.

## [1.7.1] - 2026-12-22

### Fixed
- On the Network page, the dot in front of the starting point is visible in dark mode.

## [1.7.0] - 2026-12-22

### Added
- Creating and deleting proxy nodes plays a short animation until the work is done. If it fails, the form comes back with everything you entered. A new node is highlighted in the list.

### Changed
- A proxy node can be in several subscriptions. Existing subscriptions, their links and their nodes stay as they are.
- The public pages use neutral greys throughout. Dark green backgrounds left over from the previous look are gone, most visibly on Compare, the latency map and the network map. Green now marks what is online or best.

## [1.6.0] - 2026-12-22

### Fixed
- Clearing a proxy node's traffic now lasts. The next count used to add all traffic since the node was set up back onto it.
- Clearing traffic no longer turns on a node that was turned off by hand or has expired. A node stopped for using up its quota still comes back on.
- Extra traffic added for the current period ends with that period. Editing the node used to make it part of the permanent quota.
- Reducing the quota of several nodes at once works; it used to fail every time.

### Changed
- On phones, the admin's page list opens from a **Menu** button and shows every page at once instead of a strip to swipe through.
- Deleting a proxy node first lists the subscriptions and forwarding routes that depend on it.
- Proxy node cards show only Export and the on/off switch; everything else is under More. Nodes expiring within 7 days have their own filter, and the four counters at the top are gone.
- A proxy node that nobody is using is shown as Idle. It used to say Offline, although the node was working.
- Protocols are written out by name instead of two-letter badges. The create dialog shows three common protocols first.
- Page titles match the sidebar: Forwarding routes, Proxy nodes, Client subscriptions and SSH terminal.

## [1.5.0] - 2026-12-22

### Changed
- The forwarding and node pages are now part of Hop's own source. Automatic route sync, IPv4/IPv6 and external port settings, batch actions and landing machine names used to be added by a script on top of the pages; they are now written into the pages. Features and layout stay the same.

## [1.4.0] - 2026-12-22

First release of Hop, based on Pulse Observatory 1.3.3.

### Changed
- New name and icon, and one redesigned look for the public pages and the admin. The monitor page is the home page, and the admin is at `/admin` on the same address.
- Machines report every 3 seconds by default; System settings can set 1 to 60 seconds. Automatic speed tests and IP quality checks run weekly, BGP daily, and the benchmark once after a machine joins.
- Hop has its own Docker image, `ghcr.io/moli721/hop`, for x86_64 and arm64. The forwarding engine FluxLite 0.32.1 is built from its source in `fluxlite/` instead of the original author's image.

## [1.3.3] - 2026-12-21

### Added
- **Zero-Touch Online Agent Forwarding Activation (`ForwardEnrollRunner` · Agent `v2.13.0`)**: Clicking **Enable Forwarding (`＋ 开启转发`)** on an online probe-enrolled machine now automatically dispatches a one-time `/fl` enrollment task over the `pulse-agent` heartbeat channel—seamlessly triggering an in-place OTA upgrade first when the node runs an older agent (`< 2.13.0`), installing the passwordless SSH key and `Realm` binary in the background without shell-string concatenation, binding the machine automatically upon `/api/agent/forward-enroll` callback, and making it immediately available in **Web SSH Terminal**, **Forwarding Routes**, and **Proxy Nodes** with zero manual command pasting or SSH password entry.

### Improved
- **Unified Route Tracing Control (`选机器 + 全国 31 省 × 三网网格`) & `4 / 4` Baseline Machine Probes**: Removed `route` (`去回程路由追踪`) from Add/Edit Machine dialogs (retaining 4 purely machine-intrinsic probes: `ipquality`, `bgp`, `block`, `benchmark`); upgraded **Quality Checks → Return & Outbound Route Tracing** with machine selection pills and a full **31-province × 3-carrier** checkbox grid (defaulting to all 93 targets selected, seamlessly migrating existing route-enabled machines on upgrade, and unlocking full IPv4/IPv6 dual-stack tracing across any selected province), while removing the duplicate `2. 选择追踪范围` section from the **Targeted Run / Schedule (`选机 / 定时`)** modal.
- **Primary CTA Batch Selection Button on Proxy Nodes**: Upgraded the `批量选择` toggle button under **Proxy Nodes (`代理节点`)** to match the solid primary pill CTA (`btn primary` + multi-select icon) and right-edge alignment of `+ 创建节点`.

### Fixed
- **Automatic `/fl` Mount Path Self-Healing for Forwarding Enrollment URLs**: Automatically normalizes empty or root-only same-origin `PULSE_FLUX_PUBLIC_URL` values to `<admin_url>/fl` on startup, preventing `404` responses on `/enroll.sh` during bare-metal or dual-domain deployments and ensuring one-click unified machine enrollment installs both forwarding (Web SSH + Realm) and probe capabilities in a single run.

## [1.3.2] - 2026-12-21

### Improved
- **Unified Latency Task Governance & Strict Zero-Default Telemetry**: Removed per-machine latency and speedtest switches (`latency_cn`, `latency_intl`, `latency_custom`, `speedtest`) and per-machine CN range boxes from Add/Edit Machine dialogs (retaining 5 baseline machine probes: `route`, `ipquality`, `bgp`, `block`, `benchmark`); consolidated all latency probing under **Latency Tasks (`延迟任务`)** and single-thread speedtests under **Quality Checks (`质量检测`)**, defaulting to zero active probing and zero blank placeholders on the public dashboard until explicitly enabled.
- **Dual-Track CN 3-Carrier 5s Fast Probing & 60s Silent National Fallback**: Upgraded **Latency Tasks → CN 3-Carrier Latency (`全国三网延迟`)** with machine selection pills, a probe interval selector (`5s` / `10s` / `15s` / `30s` / `60s`), and 31-province × 3-carrier checkboxes—probing checked provinces at up to **5-second** real-time resolution for default public display while automatically running **60-second** background fallback across all remaining domestic provinces on selected machines so temporary visitor province switching never shows uncollected gaps.
- **Global International Latency Master Switch & Independent Return-Path Traceroute Fallback**: Added a one-click **International Node Latency (`国际节点延迟`)** master switch (`GET/POST /api/admin/latency/intl-config`, off by default) that dynamically shows or hides public international latency views/tabs, and decoupled `agent.py` return-path traceroute scheduling via `route_config.trace_targets` so return-route analysis continues operating even when zero latency tasks are active.

## [1.3.1] - 2026-12-20

### Improved
- **Symmetric Zero-Bias Latency Display (`自定义延迟任务` + `全国三网展示`)**: Decoupled background silent telemetry (which continues automatically collecting all 31 domestic provinces and 61 international targets for heatmaps, return-path traceroutes, and temporary visitor dropdowns) from public display selection; replaced the 154-row global target catalog table under **Latency Tasks** with a clean global **CN 3-Carrier Display (`全国三网展示`)** checkbox grid (`GET/POST /api/admin/latency/cn-display`) that defaults to unselected with zero hardcoded Sichuan / Beijing-Shanghai-Guangdong regional presets.
- **Unified Public Home, Overview Card (Max 6) & Latency Chart Sync**: Synchronized public dashboard home views, single-machine Overview latency cards (displaying up to the first 6 checked items or collapsing cleanly when nothing is checked), and single-machine Latency monitoring charts (displaying all checked items) while retaining province dropdown menus for temporary visitor exploration with one-click reset to admin defaults.
- **Neutral Opt-In Single-Thread Speedtest Configuration**: Removed hardcoded `Sichuan / Chongqing` and `Beijing-Shanghai-Guangdong` speedtest presets, default selections, and Sichuan-first ordering in `speed_catalog.py` and **Quality Checks → Single-Thread Speedtest**, defaulting to unselected (`targets: []`) and supporting zero-target clearing.

## [1.3.0] - 2026-12-20

### Added
- **Native IPv6, Dual-Stack & NAT Endpoint Support for `sing-box` Proxy Nodes (`flux_singbox.py`)**: Create and edit `sing-box` proxy nodes directly with **`IPv4` / `IPv6` / `双栈 (v4 + v6)`** address family selection (automatically resolving live machine public IPv6 from Pulse probe telemetry and defaulting pure-IPv6 machines to `IPv6`) plus optional custom public entry host and NAT external port mapping (blocking non-routable `fe80::/10` link-local and `fc00::/7` ULA addresses); seamlessly rewrites single-node share URIs, client outbound JSON, zero-dependency crisp SVG QR codes, and all 5 client subscription formats (`clash`, `base64`, `shadowrocket`, `loon`, `qx`, automatically expanding `dual` nodes into paired IPv4 + `[IPv6]` entries).
- **Batch Selection & Multi-Machine Parallel `sing-box` Node Management**: Added React-19 reconciliation-safe card/list checkboxes and a floating batch toolbar (`POST /fl/api/pulse-singbox/batch`) supporting one-click batch deletion, batch expiry extension/reduction or fixed/permanent expiry updates (auto-restarting expired services upon extension), batch quota top-up/reduction/override/usage-reset (auto-restarting quota-paused services upon top-up), and batch enable/disable with per-machine serialization and cross-machine bounded concurrency.
- **Compact Checkbox Grid & Atomic Batch Toggle for Global Latency Targets (`全球测速点`)**: Added a compact 31-province × 3-carrier and grouped international checkbox/pill panel as the default view under **Latency Tasks → Global Speed Targets** (with one-click province/group toggles, quick presets, a `点选面板 / 详细列表` switch, and `POST /api/admin/targets/batch-toggle` single-transaction persistence).

### Improved
- **Clearer Admin Workspace Naming**: Renamed the sidebar item and view title from `观测端点` to `质量检测`, simplified `IP 质量免费 API Key 与周期配置` to `IP 质量检测`, and renamed `观测端点目录` under Latency Tasks to `全球测速点`.

## [1.2.1] - 2026-12-20

### Fixed
- **Triple-Layer Embedded Workspace Lock & Top-Level `/fl` Redirect Guard**: Direct top-level browser navigation to `/fl`, `/fl/`, or `/fl/?tab=*` (`Sec-Fetch-Dest: document`) now automatically `302` redirects back to the unified **Pulse Observatory** Admin Console (`/#fl-*` on dedicated admin domains, `/admin#fl-*` on single-domain deployments) instead of exposing the standalone `fluxlite` shell, while normalizing embedded HTML `<title>` tags to `心率跳动 · 控制台` to keep browser autocomplete history clean.
- **Reverse-Proxy Query Self-Healing & CSS Shell Safeguard**: Synchronously restores stripped `?embed=1`, `brand`, `tab`, and `theme` parameters inside the same-origin admin `<iframe>` before the SPA bundle boots (preventing misconfigured third-party Nginx / panel proxies from falling back to standalone layout) and enforces a strict CSP-safe CSS guard hiding standalone sidebar, mascot, and topbar elements.

## [1.2.0] - 2026-12-20

### Added
- **Native Streamable HTTP & Zero-Dependency `stdio` MCP Server (`mcp_server.py` + `pulse_mcp_stdio.py`)**: Built-in pure Python standard-library Model Context Protocol server supporting multi-version protocol negotiation (`2025-06-18` / `2025-03-26` / `2024-11-05`), stateful and stateless `Mcp-Session-Id` operation, dual-domain physical isolation (`404` on public dashboard hosts), zero-Caddy-reload remote endpoint `/api/admin/mcp` (plus `/api/mcp` alias), and a one-click downloadable single-file `pulse_mcp_stdio.py` local bridge for **Antigravity, Claude Code, Codex, and Cursor**.
- **18 Full-Stack Observatory, Smart Selection & Forwarding Orchestration Tools**: Exposes read-only and read-write tools covering cluster health summaries, 9-dimension single-machine inspection, carrier/province/evening-peak latency analysis, return-path traceroutes, daily traffic ledger & billing-cycle calibration, multi-criteria smart VPS recommendation, instant diagnostic triggers, multi-hop `Realm` route creation/editing/toggling/instant deletion via `FluxRouteOrchestrator`, `sing-box` proxy node inspection/control, and 5-format client subscription management.
- **Controlled Non-Interactive Node SSH Execution & Command Guardrails (`mcp_ssh.py`)**: Optional `pulse_ssh_exec` tool reuses the built-in forwarding engine's `AES-256-GCM` encrypted node credentials over loopback WebSSH with clean ANSI/echo stripping, deterministic exit-code framing, concurrency semaphores, and sliding-window truncation safety; enforces command-position high-risk guardrails (blocking destructive power/format/credential-tampering commands while allowing `last reboot`, `cat /etc/passwd`, `journalctl`, `mtr`, `ss`, etc.) with full security audit logging.
- **Multi-Token MCP Access Panel in Personal Center (`个人中心 -> MCP 智能接入`)**: New zero-inline-style collapsible management panel supporting `pmcp_` high-entropy token issuance (storing only `SHA-256` hashes and masked prefixes with constant-time comparison and independent brute-force rate limiting), live per-token `只读监控` / `读写编排` and independent `允许节点 SSH` permission pills, call count / last-tool telemetry, instant disable/revocation, and ready-to-copy configurations for Antigravity, Claude Code, Codex, and Cursor across both remote HTTP and local `stdio` transports.

## [1.1.6] - 2026-12-19

### Improved
- **Save-to-Deploy Automatic Forwarding & Four-State Sync UX**: Creating (`POST /fl/api/routes`) or editing (`PUT /fl/api/routes/{id}`) an enabled forwarding route now automatically queues background SSH deployment through `FluxRouteOrchestrator`—closing the drawer immediately while coalescing rapid consecutive edits by generation, avoiding redundant SSH runs on display-name or quota-only edits, masking transient 10-second sampler false-negative states during initial rollout, refreshing embedded React route states within `< 0.3s` of completion, and adapting route action buttons across card, compact, and lane views (`同步中…` / quiet secondary `重下发` when healthy / highlighted `重新同步` on drift or error) with zero inline styles.
- **Sub-100ms Instant Forwarding Route Deletion & Per-Node FIFO Serialization**: Deleting a forwarding route (`DELETE /fl/api/routes/{id}`) now verifies session ownership, applies dual server/client tombstones across `/routes`, `/status`, `/traffic`, `/quotas`, `/online-ips`, and `/routes/order`, and returns in `< 0.1s` while tearing down remote `Realm` units and `FLUXLITE_ACCT` byte counters asynchronously; an all-or-nothing per-node-set and route-name FIFO reservation scheduler serializes same-machine socket/NAT scans, `iptables` updates, and node deletions to prevent port/name conflicts on immediate recreation and surface offline node leftovers non-blockingly in the console header.

## [1.1.5] - 2026-12-18

### Added
- **MB Precision Option for Billing-Cycle Traffic Calibration**: Added `MB` alongside `GB` and `TB` in both the **Edit Machine** (`校准本周期已用`) and **Add Machine / Enrollment Preset** (`本周期已用流量`) unit selectors so freshly reset cycles with sub-gigabyte usage (e.g., `381.11 MB`) can be entered directly without manual unit conversion.

## [1.1.4] - 2026-12-18

### Improved
- **Sub-100ms Instant Machine & Target Deletion**: Replaced synchronous multi-million-row `latency_samples` / rollup B-Tree erasures during `POST /api/admin/nodes/{id}/delete` and `POST /api/admin/targets/{id}/delete` with a durable `latency_purge_queue` and background micro-batch reaper (lock-free `rowid` / PK pre-reads + `< 4ms` micro-transactions + automatic resume on restart), eliminating 15–35s write-lock stalls on multi-gigabyte databases and avoiding empty `peer_node_id` full-table scans on `route_traces`.
- **Non-Blocking Forwarder Node Unlink on Delete**: Admin Console machine deletion now skips synchronous remote SSH teardown by default (`force_flux: true`, avoiding 3–10s SSH timeouts on offline or destroyed VPS instances while preserving all `< 3ms` active-route, jump-host, and subscription `409` safety guards), with an optional checkbox on online forwarding nodes when remote SSH component removal is desired.

## [1.1.3] - 2026-12-18

### Fixed
- **Forwarding Route Landing Flags & Probe-Only Node Recognition**: Forwarding route cards and lane lists now automatically match landing target IPs/IPv6s against all Pulse probe nodes (including probe-only machines that have not enabled forwarding, displaying both their region flag and `落地目标 · <机器名>`), and properly unpack linked forwarder node snapshots when resolving & caching country flags for external non-panel landing IPs.

## [1.1.1] - 2026-12-17

### Added
- **Manual Billing-Cycle Traffic Calibration**: Added a `GB` / `TB` current-cycle used traffic calibration input to both the **Edit Machine** dialog (`校准本周期已用`) and **Add Machine / Enrollment Preset** (`本周期已用流量`), allowing operators to align mid-cycle or reinstalled VPS traffic quotas directly with upstream provider panels without altering the permanent daily traffic ledger; cycle-scoped offsets automatically expire on the next billing reset date.

## [1.1.0] - 2026-12-17

### Added
- **All-in-One Default Docker Image & Installer**: Official `ghcr.io/kukumi1/pulse-observatory` multi-arch container (`amd64` / `arm64`) and `install.sh` now bundle and enable both the 1-second Pulse probe server and the built-in forwarding engine (`Realm` + `sing-box` + `Clients Subscriptions` + `Traffic Audit` + `Web SSH`) out of the box—no second container or extra flags required (`PULSE_ENABLE_FORWARDER=false` or `--without-forwarder` remains available for pure probe-only deployments).
- **Single-Port HTTP / SSE / WebSocket Transparent Proxy (`flux_proxy.py`)**: Native loopback reverse proxy inside `pulse-server` transparently serves `/fl/*`, `/sub/*`, `/telegram*`, chunked SSE (`/fl/api/events`), and detached full-duplex WebSockets (`/fl/api/nodes/{id}/console`, `/api/agent/ws`) over a single container/host port while strictly blocking external access to `/api/internal*` (`404`) and enforcing dual-domain isolation boundaries.
- **Zero-Touch Forwarder Account Bootstrap & Password Sync**: Fresh installations and upgrades from `v1.0.0` automatically initialize the empty forwarding database with the administrator's Pulse credentials on startup/login and keep Web SSH terminal unlock passwords synchronized when changed in the Pulse account center.
- **Comprehensive Full-Feature Documentation & Quick Navigation**: Expanded `README.md` quick navigation and the VitePress documentation site with in-depth guides covering all 4 public views, 9-tab node diagnostics, single-machine unified base, NAT port pools, IPv6 single-stack/mapped entries, `sing-box` 8-protocol isolation & external adoption, 5-format subscriptions, 3-second memory-only traffic audit, and Telegram Bot / Mini App management.

### Fixed
- Fixed single-domain Caddy and single-port proxy routing rules so `/api/agent/ws` and `/api/agent/binary` never collide with Pulse probe endpoints (`/api/agent/enroll`, `/api/agent/heartbeat`) and `/enroll.sh` remains orthogonal to `/fl/enroll.sh`.
- Upgraded `install.sh` pre-upgrade SQLite backup to `VACUUM INTO` for lock-free snapshots under high-frequency heartbeats.

## [1.0.0] - 2026-12-17

### Added
- **1-Second Real-Time Observatory**: High-frequency SSE live stream (`/api/nodes/stream`, `/api/admin/stream`) with sub-second CPU, memory, disk, and bandwidth telemetry, 3D interactive globe, Komari-style multi-density monitor view (4 density modes), multi-node side-by-side latency comparison, and cross-region mesh calculator.
- **Multi-Carrier Dual-Stack Latency & 5s Custom Pulses**: Province-level China Telecom / Unicom / Mobile IPv4 & IPv6 latency tracking, 5-second custom TCP/ICMP latency tasks with per-node overview card pinning, automatic IPv4/IPv6 grouping, and smart hiding of IPv4-only nodes in IPv6 views.
- **Deep Network Diagnostics**: Return-path traceroute tracking with route-change alerts (CN2 GIA / 9929 / CMIN2 / 163 / 4837), multi-carrier speed tests, RIPEstat BGP & RPKI inspection, IP quality scoring, and TCP/ICMP block detection.
- **Permanent Daily Traffic Ledger & Quota Circuit Breaker**: Persistent daily RX/TX ledger with configurable billing cycles, unidirectional/bidirectional accounting, threshold alerts, and automatic suspension of bandwidth-heavy speed tests upon quota exhaustion.
- **Dynamic Site Branding & Hero Plaque**: Runtime-configurable site title and hero illustration plaque slogans directly from the Admin Console (`Personal Center -> Site Branding`) without modifying source code.
- **Privacy-First Architecture & Dual-Domain Isolation**: Zero public exposure of raw server IPs, hostnames, custom probe endpoints, or machine expiration dates; first-class physical domain isolation between public dashboard and admin console; strict zero-inline Content Security Policy (CSP).
- **Lock-Free Online Backups & Open-Source Packaging**: MVCC `VACUUM INTO` online SQLite backups (paired dual-database rotation when the forwarding companion engine is enabled), one-line Linux installer (`install.sh`), non-root multi-arch Docker image (`amd64` / `arm64`), and full unit + headless browser E2E test suites.
