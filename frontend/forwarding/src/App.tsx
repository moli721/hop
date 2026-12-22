import { lazy, Suspense, useEffect, useEffectEvent, useRef, useState } from "react";
import { api, isTelegramMode } from "./api";
import { ThemeProvider, useTheme, useThemeState } from "./theme";
import { TelegramApp } from "./pages/TelegramApp";
import { Login } from "./pages/Login";
import { Recovery } from "./pages/Recovery";
import { Routes } from "./pages/Routes";
import { TrafficAudit } from "./pages/TrafficAudit";
import { SingBox } from "./pages/SingBox";
import { Subscriptions } from "./pages/Subscriptions";

// 终端页连同 xterm 一起单独打包：不开终端的人不该为它下载一份终端模拟器。
const Console = lazy(() => import("./pages/Console").then((m) => ({ default: m.Console })));

const TABS = ["routes", "singbox", "subscriptions", "traffic-audit", "console"] as const;
type Tab = (typeof TABS)[number];
type AuthState = "checking" | "in" | "out";

function isTab(value: unknown): value is Tab {
  return TABS.includes(value as Tab);
}

function initialTab(): Tab {
  // The tab leaves the address once read, so a reloaded frame asks the admin around it.
  const wanted = new URLSearchParams(window.location.search).get("tab") ?? window.parent.location.hash.replace("#fl-", "");
  return isTab(wanted) ? wanted : "routes";
}

function initialConsoleNode(): number | null {
  const node = Number(new URLSearchParams(window.location.search).get("node"));
  return Number.isSafeInteger(node) && node > 0 ? node : null;
}

export function App() {
  const theme = useThemeState();
  return (
    <ThemeProvider value={theme}>
      {isTelegramMode() ? <TelegramApp /> : <Shell />}
    </ThemeProvider>
  );
}

/** The pages inside the admin's frame. The admin owns the navigation and the session. */
function Shell() {
  const [authState, setAuthState] = useState<AuthState>("checking");
  const [ssoState, setSSOState] = useState<"waiting" | "checking" | "fallback">("waiting");
  const sessionCheck = useRef(0);
  const [recovering, setRecovering] = useState(false);
  const [tab, setTab] = useState<Tab>(initialTab);
  const [consoleNode, setConsoleNode] = useState(initialConsoleNode);
  const { setTheme } = useTheme();

  async function checkSession() {
    const sequence = ++sessionCheck.current;
    try {
      await api.me();
      if (sequence !== sessionCheck.current) return;
      setSSOState("waiting");
      setAuthState("in");
    } catch {
      if (sequence !== sessionCheck.current) return;
      setSSOState((state) => state === "checking" ? "fallback" : state);
      setAuthState("out");
    }
  }

  useEffect(() => {
    // Consume the deep link only after both initializers have run. Keep the
    // mount, theme, other query parameters and hash intact on refresh.
    const url = new URL(window.location.href);
    if (url.searchParams.has("tab")) {
      url.searchParams.delete("tab");
      url.searchParams.delete("node");
      window.history.replaceState(window.history.state, "", url);
    }
    void checkSession();
    return () => { sessionCheck.current++; };
  }, []);

  const onParentMessage = useEffectEvent((event: MessageEvent) => {
    if (event.origin !== window.location.origin || event.source !== window.parent) return;
    const { data } = event;
    if (data?.type === "hop:navigate") {
      if (!isTab(data.tab)) return;
      if (data.tab === "console" && Number.isSafeInteger(data.nodeId) && data.nodeId > 0) setConsoleNode(data.nodeId);
      setTab(data.tab);
    } else if (data?.type === "hop:theme" && (data.theme === "light" || data.theme === "dark")) {
      setTheme(data.theme);
    } else if (data?.type === "hop:sso-ready") {
      if (authState === "out") setSSOState("checking");
      void checkSession();
    }
  });

  useEffect(() => {
    const receive = (event: MessageEvent) => onParentMessage(event);
    window.addEventListener("message", receive);
    return () => window.removeEventListener("message", receive);
  }, []);

  useEffect(() => {
    if (authState !== "out" || ssoState !== "waiting") return;
    window.parent.postMessage({ type: "hop:forwarder-need-sso" }, window.location.origin);
    const timer = window.setTimeout(() => setSSOState("fallback"), 2500);
    return () => window.clearTimeout(timer);
  }, [authState, ssoState]);

  if (authState === "checking" || (authState === "out" && ssoState !== "fallback")) {
    return <div className="login-wrap muted" role="status">正在同步管理台会话…</div>;
  }
  if (authState === "out") {
    return recovering
      ? <Recovery onBack={() => setRecovering(false)} />
      : <Login onAuthenticated={() => void checkSession()} onForgotPassword={() => setRecovering(true)} />;
  }

  return (
    <div className="app app-embedded">
      <main className="main">
        <div className="main-inner">
          {tab === "routes" && <Routes />}
          {tab === "singbox" && <SingBox />}
          {tab === "subscriptions" && <Subscriptions />}
          {tab === "traffic-audit" && <TrafficAudit />}
          {tab === "console" && (
            <Suspense fallback={<p className="muted">正在载入终端…</p>}>
              <Console initialNode={consoleNode} />
            </Suspense>
          )}
        </div>
      </main>
    </div>
  );
}
