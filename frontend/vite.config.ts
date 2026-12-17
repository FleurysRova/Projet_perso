import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// In dev (`npm run dev`), /api and /ws are proxied to the nginx of the Docker stack.
const backend = process.env.VITE_BACKEND_URL ?? "http://localhost:8088";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/api": backend,
      "/ws": { target: backend, ws: true },
    },
  },
  build: {
    target: "es2020",
    sourcemap: false,
  },
});
