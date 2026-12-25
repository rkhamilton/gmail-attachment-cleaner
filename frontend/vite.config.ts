import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The start command builds the interface with this file on users' computers, which don't have the test tools.
// The settings for tests are in vitest.config.ts.
//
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
});
