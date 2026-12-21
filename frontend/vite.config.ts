import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// During development, `npm run dev` serves the interface and passes API calls to the server started with
// `uv run --project backend start --dev`.
const backend = "http://127.0.0.1:8765";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": { target: backend, changeOrigin: true },
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
    include: ["src/**/*.test.{ts,tsx}"],
  },
});
