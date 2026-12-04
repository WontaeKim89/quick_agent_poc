import { resolve } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev: proxy the agent API so the UI and API share an origin (no CORS, SSE passes through).
// Two pages: the chat (/) and the debug window (/debug/), same origin so BroadcastChannel connects them.
export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { "/agent": process.env.AGENT_API ?? "http://127.0.0.1:8000" } },
  build: { rollupOptions: { input: { main: resolve(__dirname, "index.html"), debug: resolve(__dirname, "debug/index.html") } } },
});
