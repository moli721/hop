import { defineConfig } from "vitepress";

const repo = "https://github.com/moli721/hop";

export default defineConfig({
  title: "Hop",
  titleTemplate: ":title · Hop 文档",
  description: "Hop 的使用文档：安装面板、接入 VPS、看延迟和流量、做端口转发和代理节点。",
  lang: "zh-CN",
  cleanUrls: true,
  lastUpdated: true,
  srcExclude: ["ROADMAP.md"],
  head: [["link", { rel: "icon", type: "image/svg+xml", href: "/favicon.svg" }]],
  themeConfig: {
    logo: "/favicon.svg",
    logoLink: { link: "/", target: "_self" }, // the home page is public/index.html, outside VitePress
    nav: [
      { text: "安装", link: "/guide/install" },
      { text: "常见问题", link: "/guide/faq" },
      { text: "更新日志", link: `${repo}/blob/main/CHANGELOG.md` },
    ],
    sidebar: [
      {
        text: "开始",
        items: [
          { text: "认识 Hop", link: "/guide/what-is-hop" },
          { text: "安装", link: "/guide/install" },
          { text: "域名与反向代理", link: "/guide/reverse-proxy" },
          { text: "接入第一台机器", link: "/guide/add-machine" },
        ],
      },
      {
        text: "看机器",
        items: [
          { text: "监控与探针页", link: "/guide/monitor" },
          { text: "延迟检测", link: "/guide/latency" },
          { text: "测速与路由", link: "/guide/speed-and-route" },
          { text: "流量与费用", link: "/guide/traffic-and-cost" },
          { text: "对比与组网", link: "/guide/compare-and-network" },
        ],
      },
      {
        text: "转发与节点",
        items: [
          { text: "端口转发", link: "/guide/port-forwarding" },
          { text: "代理节点与订阅", link: "/guide/proxy-nodes" },
          { text: "网页终端", link: "/guide/web-terminal" },
        ],
      },
      {
        text: "维护",
        items: [
          { text: "告警与 Telegram", link: "/guide/alerts" },
          { text: "让 AI 帮忙运维", link: "/guide/mcp" },
          { text: "备份与升级", link: "/guide/backup-and-upgrade" },
          { text: "常见问题", link: "/guide/faq" },
        ],
      },
      {
        text: "参考",
        items: [
          { text: "环境变量", link: "/guide/environment" },
          { text: "架构说明", link: "/guide/architecture" },
        ],
      },
    ],
    socialLinks: [{ icon: "github", link: repo, ariaLabel: "GitHub 仓库" }],
    search: {
      provider: "local",
      options: {
        translations: {
          button: { buttonText: "搜索", buttonAriaLabel: "搜索文档" },
          modal: {
            displayDetails: "显示详细内容",
            resetButtonTitle: "清空",
            backButtonTitle: "关闭",
            noResultsText: "没有找到",
            footer: {
              selectText: "打开",
              selectKeyAriaLabel: "回车键",
              navigateText: "切换",
              navigateUpKeyAriaLabel: "上方向键",
              navigateDownKeyAriaLabel: "下方向键",
              closeText: "关闭",
              closeKeyAriaLabel: "Esc 键",
            },
          },
        },
      },
    },
    footer: {
      message:
        '基于 <a href="https://github.com/kukumi1/pulse-observatory">kukumi1/pulse-observatory</a>，按 Apache-2.0 协议开源',
    },
    outline: { level: [2, 3], label: "本页目录" },
    docFooter: { prev: "上一页", next: "下一页" },
    lastUpdated: { text: "最后更新" },
    returnToTopLabel: "回到顶部",
    sidebarMenuLabel: "目录",
    skipToContentLabel: "跳到正文",
    darkModeSwitchLabel: "深浅色",
    lightModeSwitchTitle: "切换到浅色",
    darkModeSwitchTitle: "切换到深色",
    notFound: {
      title: "没有这个页面",
      quote: "地址可能写错了，或者页面已经改名。",
      linkLabel: "回到首页",
      linkText: "回到首页",
    },
  },
  markdown: {
    codeCopyButtonTitle: "复制",
    container: { tipLabel: "提示", warningLabel: "注意", dangerLabel: "危险", infoLabel: "说明", detailsLabel: "详细信息" },
  },
});
