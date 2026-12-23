export type TelegramTab = "dashboard" | "routes" | "nodes" | "singbox";

export function telegramTab(value: string | undefined): TelegramTab {
  return value === "routes" || value === "nodes" || value === "singbox" ? value : "dashboard";
}

export interface TelegramWebApp {
  initData: string;
  initDataUnsafe?: { start_param?: string };
  colorScheme: "light" | "dark";
  onEvent: (name: "themeChanged", run: () => void) => void;
  ready: () => void;
  expand: () => void;
}

declare global {
  interface Window { Telegram?: { WebApp?: TelegramWebApp }; }
}

let sdkPromise: Promise<TelegramWebApp> | undefined;

export function loadTelegramSDK(): Promise<TelegramWebApp> {
  if (window.Telegram?.WebApp) return Promise.resolve(window.Telegram.WebApp);
  if (!sdkPromise) {
    sdkPromise = new Promise<TelegramWebApp>((resolve, reject) => {
      const script = document.createElement("script");
      script.src = "https://telegram.org/js/telegram-web-app.js";
      script.async = true;
      const timeout = window.setTimeout(() => finish(new Error("Telegram 组件加载超时，请重新打开面板")), 15000);
      function finish(error?: Error) {
        window.clearTimeout(timeout);
        script.onload = null;
        script.onerror = null;
        if (error) reject(error);
        else if (window.Telegram?.WebApp) resolve(window.Telegram.WebApp);
        else reject(new Error("请从 Telegram 机器人打开面板"));
      }
      script.onload = () => finish();
      script.onerror = () => finish(new Error("Telegram 组件加载失败，请重新打开面板"));
      document.head.append(script);
    });
  }
  return sdkPromise;
}

// A rejected exchange is deliberately retained: retrying single-use initData is
// not authentication recovery. The user must reopen from the bot with fresh data.
export function singleUseExchange<T>(request: (data: string) => Promise<T>): (data: string) => Promise<T> {
  let exchange: { data: string; promise: Promise<T> } | undefined;
  return (data) => {
    if (!exchange || exchange.data !== data) exchange = { data, promise: request(data) };
    return exchange.promise;
  };
}
