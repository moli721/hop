# 安全策略与隐私边界（Security Policy）

## 安全架构设计

1. **受控节点零入站暴露**：`hop-agent` 仅以普通出站 HTTPS 请求向管理站上报采样，不在被监控 VPS 上监听任何端口，也不提供任意远程 Shell 执行接口。
2. **公开端零敏感字段序列化**：公开 API（`/api/nodes`、`/api/nodes/live`、`/api/nodes/stream` 等）采用严格白名单序列化，绝不向访客返回节点真实公网 IPv4 / IPv6、主机名、自定义探测目标 IP、到期日期（`expires_at`）或后台配置。
3. **前后台物理域名隔离与严格 CSP**：推荐生产环境将公开站与管理站拆分至不同域名，公开站硬拦截 `/admin*` 返回 `404`；全站启用严格 `Content-Security-Policy`（禁止内联脚本与内联样式，防 XSS 注入）。
4. **转发模块不对外监听**：负责登录机器和下发配置的程序由面板启动，只通过仅属主可读写的本机套接字与面板通信，不开放任何端口；后台登录、来源校验和终端解锁都由面板统一检查。

## 报告安全漏洞

**请勿在公开 GitHub Issue 中披露潜在安全漏洞。**

请直接通过本仓库的 **[GitHub Private Vulnerability Reporting](https://github.com/moli721/hop/security/advisories/new)** 私密提交漏洞详情、复现步骤与影响范围。我们会在收到报告后尽快响应并发布修复版本。
