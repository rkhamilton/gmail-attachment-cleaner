import { defineConfig } from "@playwright/test";

// Whole-app tests: the real interface and server, with Google and Gmail replaced by fakes.
// Run `npm run build` first; the server serves the built interface.
// first-run.spec.ts starts from nothing; browse.spec.ts uses a second server, already signed in to a
// mailbox of a few thousand emails.
const port = 8799;
const browsePort = 8798;

export default defineConfig({
  testDir: "e2e",
  workers: 1, // each server is shared by the tests that use it
  use: { baseURL: `http://127.0.0.1:${port}`, screenshot: "only-on-failure" },
  webServer: [
    {
      command: `uv run python -m tests.e2e_server --port ${port}`,
      cwd: "../backend",
      url: `http://127.0.0.1:${port}/api/health`,
      reuseExistingServer: false,
    },
    {
      command: `uv run python -m tests.e2e_server --port ${browsePort} --signed-in`,
      cwd: "../backend",
      url: `http://127.0.0.1:${browsePort}/api/health`,
      reuseExistingServer: false,
    },
  ],
});
