import path from "node:path";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

/**
 * Dev proxy: forward API paths to uvicorn on :8000 so the frontend
 * stays same-origin (no CORS). In prod both apps sit behind one origin.
 */
export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "src"),
    },
  },
  server: {
    port: 5173,
    proxy: {
      "/chapters": {
        target: "http://localhost:8000",
        changeOrigin: false,
      },
      "/jobs": {
        target: "http://localhost:8000",
        changeOrigin: false,
      },
      "/healthz": "http://localhost:8000",
    },
  },
});
