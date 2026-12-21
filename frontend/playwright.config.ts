import { defineConfig } from "@playwright/test";

// Whole-app tests: the real interface and server, with Google and Gmail replaced by fakes.
// Run `npm run build` first; the server serves the built interface.
const port = 8799;

export default defineConfig({
  testDir: "e2e",
  use: { baseURL: `http://127.0.0.1:${port}`, screenshot: "only-on-failure" },
  webServer: {
    command: `uv run python -m tests.e2e_server --port ${port}`,
    cwd: "../backend",
    url: `http://127.0.0.1:${port}/api/health`,
    reuseExistingServer: false,
  },
});
