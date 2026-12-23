import { useEffect, useState } from "react";
import { LayoutDashboard, Network, Server, Waypoints } from "lucide-react";
import { api } from "../api";
import { Banner } from "../components/Modal";
import { loadTelegramSDK, singleUseExchange, telegramTab, type TelegramTab } from "../lib/telegram";
import { setPlace } from "../place";
import { Dashboard } from "./Dashboard";
import { Routes } from "./Routes";
import { Nodes } from "./Nodes";
import { SingBox } from "./SingBox";

// Telegram initData is single-use server-side. React StrictMode replays effects
// in development, so share the in-flight exchange rather than spending it twice.
const authenticate = singleUseExchange(api.telegramAuth);

const EXPIRED = "登录已过期，请关闭后从机器人重新打开面板。";
const NOTICE_MS = 6000;

const tabs = [
  { id: "dashboard", label: "仪表盘", icon: LayoutDashboard },
  { id: "routes", label: "链路", icon: Waypoints },
  { id: "nodes", label: "机器", icon: Server },
  { id: "singbox", label: "节点", icon: Network },
] as const;

export function TelegramApp({ paint }: { paint: (dark: boolean) => void }) {
  const [authenticated, setAuthenticated] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState<{ message: string; isError?: boolean } | null>(null);
  const [tab, setTab] = useState<TelegramTab>("dashboard");

  useEffect(() => {
    let active = true;
    let expiry: number | undefined;
    const signOut = () => {
      setPlace({ token: "" });
      setAuthenticated(false);
      setError(EXPIRED);
    };
    setPlace({ token: "", onUnauthorized: signOut, tell: (message, isError) => setNotice({ message, isError }) });
    void (async () => {
      try {
        const app = await loadTelegramSDK();
        if (!app.initData) throw new Error("请从 Telegram 机器人里点“打开面板”，不能直接访问这个地址。");
        const themed = () => paint(app.colorScheme === "dark");
        themed();
        app.onEvent("themeChanged", themed);
        const session = await authenticate(app.initData);
        if (!active) return;
        const lifetime = Date.parse(session.expires_at) - Date.now();
        if (!(lifetime > 0)) throw new Error(EXPIRED);
        setPlace({ token: session.token });
        setTab(telegramTab(new URLSearchParams(window.location.search).get("tab") ?? app.initDataUnsafe?.start_param));
        setError("");
        setAuthenticated(true);
        app.ready();
        app.expand();
        expiry = window.setTimeout(signOut, Math.min(lifetime, 2147483647));
      } catch (err) {
        if (active) setError(err instanceof Error ? err.message : "验证失败，请从机器人重新打开面板");
      }
    })();
    return () => {
      active = false;
      window.clearTimeout(expiry);
    };
  }, []);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), NOTICE_MS);
    return () => window.clearTimeout(timer);
  }, [notice]);

  if (!authenticated) {
    return (
      <main className="telegram-entry">
        <h1>Hop · Telegram</h1>
        {error ? <Banner kind="err">{error}</Banner> : <p role="status">正在验证 Telegram 身份…</p>}
        <p className="hint">只有后台告警设置里 Chat ID 对应的本人能打开，并且要先在那里开启「允许在 Telegram 里查看和管理转发」。</p>
      </main>
    );
  }

  return (
    <div className="telegram-app">
      <nav className="telegram-nav" aria-label="面板导航">
        {tabs.map(({ id, label, icon: Icon }) => (
          <button key={id} className={`btn${tab === id ? " primary" : ""}`} aria-current={tab === id ? "page" : undefined} onClick={() => setTab(id)}>
            <Icon size={17} />{label}
          </button>
        ))}
      </nav>
      <main className="telegram-content">
        {notice && <Banner kind={notice.isError ? "err" : "ok"}>{notice.message}</Banner>}
        {tab === "dashboard" && <Dashboard onNavigate={setTab} />}
        {tab === "routes" && <Routes />}
        {tab === "nodes" && <Nodes />}
        {tab === "singbox" && <SingBox />}
      </main>
    </div>
  );
}
