# 节点接入、三网/国际延迟、BGP 与 IP 质量说明

## 1. 一键接入被监控 VPS

1. 登录管理后台 `/admin`，进入 **「工作空间 → 机器」**，点击 **「＋ 新增机器」**。
2. 复制弹窗内生成的一次性单行接入命令（令牌有效期 15 分钟），在目标 Linux VPS 以 `root` 或 `sudo` 执行。
3. 支持 `systemd`（Debian / Ubuntu / CentOS / Rocky）与 `OpenRC`（Alpine LXC / 128MB NAT 机器）。Agent 仅主动向管理站发起 HTTPS 心跳与观测上报，**不在被监控机器上开启任何入站监听端口**。
4. 收到首次心跳后，可在机器列表点击「编辑」填写商家、规格、价格、月流量配额与测试项开关，点击「发布」后即出现在公开大屏。

## 2. 更新已有节点的 Agent

管理后台支持一键批量下发 Agent OTA 升级；也可在被监控 VPS 上手动执行无损热更新（保留原有凭据）：

```bash
(umask 077; t=$(mktemp) || exit; trap 'rm -f "$t"' EXIT; curl --proto '=https' -fsS https://hop.example.com/update-agent.sh -o "$t" && sudo sh "$t" --system)
```

## 3. BGP 路由观测与 IP 质量报告

- **BGP 观测**：在后台机器操作中触发或自动采集，服务端通过 RIPEstat Network Info、RIS Looking Glass 与 RPKI 公开接口聚合起源 ASN、上游路径与 RPKI 状态，分开展示 IPv4 与 IPv6。
- **IP 质量**：支持后台配置自动定期检测或手动导入标准 JSON 报告；公开前台仅展示白名单评级指标，**严格剥离并隐藏所有机器真实公网 IPv4 / IPv6 地址与分享链接**。
