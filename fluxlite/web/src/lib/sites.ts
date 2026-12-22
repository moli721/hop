/** Who a host belongs to, in the name people know it by. Matched on the end of the host. */
const SITES: [string, string][] = [
  ["youtube.com", "YouTube"], ["ytimg.com", "YouTube"], ["googlevideo.com", "YouTube"], ["youtu.be", "YouTube"],
  ["google.com", "Google"], ["googleapis.com", "Google"], ["gstatic.com", "Google"], ["googleusercontent.com", "Google"],
  ["github.com", "GitHub"], ["githubusercontent.com", "GitHub"], ["githubassets.com", "GitHub"],
  ["openai.com", "ChatGPT"], ["chatgpt.com", "ChatGPT"], ["oaistatic.com", "ChatGPT"], ["oaiusercontent.com", "ChatGPT"],
  ["claude.ai", "Claude"], ["claude.com", "Claude"], ["anthropic.com", "Claude"],
  ["telegram.org", "Telegram"], ["t.me", "Telegram"],
  ["x.com", "X"], ["twitter.com", "X"], ["twimg.com", "X"], ["t.co", "X"],
  ["facebook.com", "Facebook"], ["fbcdn.net", "Facebook"],
  ["instagram.com", "Instagram"], ["cdninstagram.com", "Instagram"],
  ["whatsapp.com", "WhatsApp"], ["whatsapp.net", "WhatsApp"],
  ["tiktok.com", "TikTok"], ["tiktokcdn.com", "TikTok"], ["tiktokv.com", "TikTok"],
  ["discord.com", "Discord"], ["discord.gg", "Discord"], ["discordapp.com", "Discord"], ["discordapp.net", "Discord"],
  ["reddit.com", "Reddit"], ["redd.it", "Reddit"], ["redditstatic.com", "Reddit"],
  ["netflix.com", "Netflix"], ["nflxvideo.net", "Netflix"], ["nflximg.net", "Netflix"], ["nflxso.net", "Netflix"],
  ["spotify.com", "Spotify"], ["scdn.co", "Spotify"], ["spotifycdn.com", "Spotify"],
  ["steampowered.com", "Steam"], ["steamcommunity.com", "Steam"], ["steamstatic.com", "Steam"],
  ["wikipedia.org", "维基百科"], ["wikimedia.org", "维基百科"],
  ["notion.so", "Notion"], ["notion.com", "Notion"],
  ["apple.com", "苹果"], ["icloud.com", "苹果"], ["icloud-content.com", "苹果"], ["mzstatic.com", "苹果"],
  ["microsoft.com", "微软"], ["live.com", "微软"], ["office.com", "微软"], ["office365.com", "微软"], ["windowsupdate.com", "微软"], ["bing.com", "微软"], ["msn.com", "微软"],
  ["amazonaws.com", "亚马逊云"], ["cloudflare.com", "Cloudflare"],
  ["weixin.qq.com", "微信"], ["wechat.com", "微信"], ["qq.com", "腾讯"], ["baidu.com", "百度"],
  ["bilibili.com", "哔哩哔哩"], ["hdslb.com", "哔哩哔哩"], ["bilivideo.com", "哔哩哔哩"],
  ["taobao.com", "淘宝"], ["alicdn.com", "阿里"], ["douyin.com", "抖音"],
];

/** Addresses apps and systems open only to see whether the network works. */
const PROBES = new Set([
  "cp.cloudflare.com", "connectivitycheck.gstatic.com", "connectivitycheck.android.com",
  "captive.apple.com", "www.msftconnecttest.com", "detectportal.firefox.com",
]);

export interface Site {
  /** Undefined when the host is not one of the well-known ones. */
  name?: string;
  /** "maybe": proxy apps time their nodes against this address, but web pages load from it too. */
  probe?: "yes" | "maybe";
}

export function siteOf(host: string, port = ""): Site {
  const name = SITES.find(([domain]) => host === domain || host.endsWith(`.${domain}`))?.[1];
  if (PROBES.has(host) || (host === "www.gstatic.com" && port === "80")) return { name, probe: "yes" };
  return host === "www.gstatic.com" ? { name, probe: "maybe" } : { name };
}

/** "host:port" → host and port; an IPv6 host keeps its brackets. */
export function splitTarget(target: string): [string, string] {
  const cut = target.lastIndexOf(":");
  if (cut <= 0 || target.slice(cut + 1).includes("]")) return [target, ""];
  return [target.slice(0, cut), target.slice(cut + 1)];
}
