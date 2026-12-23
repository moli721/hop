import { lazy, StrictMode, Suspense } from "react";
import { createRoot } from "react-dom/client";
import css from "./all.css?inline";
import "./fonts";
import { settle, type Place } from "./place";
import { Routes } from "./pages/Routes";
import { SingBox } from "./pages/SingBox";
import { Subscriptions } from "./pages/Subscriptions";
import { TrafficAudit } from "./pages/TrafficAudit";

// 终端页连同 xterm 一起单独打包：不开终端的人不该为它下载一份终端模拟器。
const Console = lazy(() => import("./pages/Console").then((m) => ({ default: m.Console })));

export type Tab = "routes" | "singbox" | "subscriptions" | "traffic-audit" | "console";

/** Draws the forwarding pages into host, in a shadow root the admin's styles cannot reach. */
export function mount(host: HTMLElement, options: Pick<Place, "publicOrigin" | "tell" | "openView" | "onUnauthorized">) {
  const shadow = host.shadowRoot ?? host.attachShadow({ mode: "open" });
  const style = document.createElement("style");
  style.textContent = css;
  shadow.replaceChildren(style);
  const { app, page } = settle(shadow, { telegram: false, api: "/api/admin/forwarding", ...options });

  const html = document.documentElement;
  const paint = () => app.classList.toggle("dark", html.dataset.theme === "dark");
  paint();
  const theme = new MutationObserver(paint);
  theme.observe(html, { attributeFilter: ["data-theme"] });

  const root = createRoot(page);
  let consoleOpened = false;
  /** A machine to open a terminal on; a new object each time, so the same one can be asked for again. */
  let wanted: { node: number } | null = null;

  return {
    /** With no tab the pages rest; open terminals stay connected. */
    show(tab: Tab | null, params?: { node?: number }) {
      if (tab === "console") {
        consoleOpened = true;
        if (params?.node) wanted = { node: params.node };
      }
      root.render(
        <StrictMode>
          {tab === "routes" && <Routes />}
          {tab === "singbox" && <SingBox />}
          {tab === "subscriptions" && <Subscriptions />}
          {tab === "traffic-audit" && <TrafficAudit />}
          {consoleOpened && (
            <div hidden={tab !== "console"}>
              <Suspense fallback={<p className="muted">正在载入终端…</p>}>
                <Console shown={tab === "console"} wanted={wanted} />
              </Suspense>
            </div>
          )}
        </StrictMode>,
      );
    },
    destroy() {
      theme.disconnect();
      root.unmount();
      shadow.replaceChildren();
    },
  };
}
