import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { isSubpathMount } from "./api";
import { applyStoredTheme } from "./theme";
import "@fontsource/ibm-plex-sans/latin-300.css";
import "@fontsource/ibm-plex-sans/latin-400.css";
import "@fontsource/ibm-plex-sans/latin-500.css";
import "@fontsource/ibm-plex-sans/latin-600.css";
import "@fontsource/ibm-plex-mono/latin-400.css";
import "@fontsource/ibm-plex-mono/latin-500.css";
import "./styles.css";
import "./hop.css";

// Opened on its own, a mounted page belongs inside the admin.
if (isSubpathMount() && window.self === window.top) {
  window.location.replace(`/admin#fl-${new URLSearchParams(window.location.search).get("tab") ?? "routes"}`);
}

applyStoredTheme();

const container = document.getElementById("root");
if (!container) {
  throw new Error("root element missing");
}

createRoot(container).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
