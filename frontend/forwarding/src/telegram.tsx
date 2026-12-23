import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./all.css";
import "./fonts";
import { settle } from "./place";
import { TelegramApp } from "./pages/TelegramApp";

const { app, page } = settle(document.body, {
  telegram: true,
  api: "/api/telegram",
  publicOrigin: () => location.origin,
  tell: () => {},
  openView: () => {},
  onUnauthorized: () => {},
});

/** Telegram's colours may differ from the system's; until it answers, the system's are the best guess. */
const paint = (dark: boolean) => app.classList.toggle("dark", dark);
paint(matchMedia("(prefers-color-scheme: dark)").matches);

createRoot(page).render(
  <StrictMode>
    <TelegramApp paint={paint} />
  </StrictMode>,
);
