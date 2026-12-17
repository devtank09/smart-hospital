import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Local dev: /api is proxied to the local nginx gateway (ADR-008).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://localhost:8080", changeOrigin: true },
    },
  },
});
