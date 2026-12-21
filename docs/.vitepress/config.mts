import { defineConfig } from "vitepress";

export default defineConfig({
  lang: "zh-CN",
  title: "心率跳动 · 使用文档",
  description: "自托管 VPS 实时监控、网络质量观测、多跳端口转发与节点订阅面板",
  base: "/pulse-observatory/",
  cleanUrls: true,
  lastUpdated: true,
  themeConfig: {
    nav: [
      { text: "首页", link: "/" },
      { text: "开始使用", link: "/OPERATIONS" },
      { text: "监控与网络", link: "/OBSERVATIONS" },
      { text: "转发与节点", link: "/FORWARDER" },
      { text: "告警与 AI", link: "/ALERTS" },
      { text: "架构", link: "/ARCHITECTURE" },
      { text: "Releases", link: "https://github.com/moli721/hop/releases" },
    ],
    sidebar: [
      {
        text: "开始使用",
        items: [
          { text: "安装面板与接入机器", link: "/OPERATIONS" },
          { text: "反向代理配置", link: "/OPERATIONS#反向代理要点" },
          { text: "备份、升级与排障", link: "/OPERATIONS#双库无锁热备与恢复" },
        ],
      },
      {
        text: "监控与网络质量",
        items: [
          { text: "公开视图与单机详情", link: "/OBSERVATIONS" },
          { text: "延迟任务（三网 / 自定义 / 国际）", link: "/OBSERVATIONS#延迟任务统一管控" },
          { text: "路由追踪与质量检测", link: "/OBSERVATIONS#回程路由与深度网络诊断" },
          { text: "流量账本与配额熔断", link: "/OBSERVATIONS#永久流量账本与配额熔断" },
        ],
      },
      {
        text: "转发、节点与终端",
        items: [
          { text: "Realm 多跳转发与终端", link: "/FORWARDER" },
          { text: "sing-box 节点与订阅", link: "/SINGBOX" },
        ],
      },
      {
        text: "告警、Telegram 与 AI 运维",
        items: [
          { text: "告警通知与 Telegram 管理", link: "/ALERTS" },
          { text: "MCP 智能接入（AI 运维）", link: "/OPERATIONS#mcp-智能接入" },
        ],
      },
      {
        text: "架构与规划",
        items: [
          { text: "系统架构说明", link: "/ARCHITECTURE" },
          { text: "路线图与已知限制", link: "/ROADMAP" },
        ],
      },
    ],
    socialLinks: [
      { icon: "github", link: "https://github.com/kukumi1/pulse-observatory" },
    ],
    search: { provider: "local" },
    outline: { level: [2, 3], label: "本页目录" },
    docFooter: { prev: "上一篇", next: "下一篇" },
    lastUpdated: { text: "最后更新" },
    returnToTopLabel: "回到顶部",
    sidebarMenuLabel: "菜单",
    darkModeSwitchLabel: "外观",
  },
});
