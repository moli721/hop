import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Served by Hop under /forwarding/. The admin imports forwarding.js by name, so that one keeps it.
export default defineConfig({
  base: "/forwarding/",
  plugins: [react()],
  build: {
    rollupOptions: {
      input: { forwarding: "src/forwarding.tsx", telegram: "telegram.html" },
      // Keeps mount exported, and leaves forwarding.js a bare re-export when other chunks share its code:
      // they would otherwise load it a second time, without the ?v= the admin asks for.
      preserveEntrySignatures: "strict",
      output: { entryFileNames: ({ name }) => (name === "forwarding" ? "forwarding.js" : "assets/[name]-[hash].js") },
    },
  },
});
