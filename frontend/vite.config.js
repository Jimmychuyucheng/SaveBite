import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 開發時由 Vite 轉送 API 和 WebSocket，避免瀏覽器跨來源連線問題。
const proxy = {
  "/api": {
    target: process.env.SAVEBITE_API_TARGET || "http://127.0.0.1:8000",
    ws: true,
    rewrite: (path) => path.replace(/^\/api/, ""),
  },
};

export default defineConfig({ plugins: [react()], server: { proxy }, preview: { proxy } });
