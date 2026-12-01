import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Dev: proxy the agent API so the UI and API share an origin (no CORS, SSE passes through).
export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { "/agent": process.env.AGENT_API ?? "http://127.0.0.1:8000" } },
});
