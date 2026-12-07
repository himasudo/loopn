import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// `npm run dev` serves the page with hot reload and sends /api to a running `loopn serve` (or `loopn up`).
// Open it as http://localhost:5173/#token=<the token loopn printed>.
const target = process.env.LOOPN_URL || "http://127.0.0.1:8470";

export default defineConfig({
  plugins: [react()],
  base: "./",
  build: {
    outDir: "dist",
    emptyOutDir: true,
    assetsInlineLimit: 100_000_000,   // everything is inlined into one page by scripts/inline.mjs
    cssCodeSplit: false,
    modulePreload: false,
    rollupOptions: { output: { codeSplitting: false } },
  },
  server: {
    proxy: { "/api": { target, changeOrigin: false, headers: { Host: "127.0.0.1" } } },
  },
});
