import type { Theme } from "vitepress";
import DefaultTheme from "vitepress/theme-without-fonts";
import "./hop.css";

export default {
  extends: DefaultTheme,
  enhanceApp({ router }) {
    // The home page is public/index.html, not a VitePress page, so it needs a full page load.
    router.onBeforeRouteChange = (to) => {
      if (to.split(/[?#]/)[0] !== "/" || location.pathname === "/") return;
      location.href = to;
      return false;
    };
  },
} satisfies Theme;
