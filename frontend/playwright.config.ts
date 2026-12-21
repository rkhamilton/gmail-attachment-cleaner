import { defineConfig } from "@playwright/test";

// Whole-app tests: the real interface and server, with Google and Gmail replaced by fakes.
// Run `npm run build` first; the server serves the built interface.
// Each file has a server to itself, so the files can run at the same time: first-run.spec.ts starts from
// nothing, and the others are already signed in to a mailbox of a few thousand emails.
const port = 8799;
const signedInPorts = { browse: 8798, marking: 8797 };

export default defineConfig({
  testDir: "e2e",
  workers: 3, // one a file; within a file, tests run in order
  use: { baseURL: `http://127.0.0.1:${port}`, screenshot: "only-on-failure" },
  webServer: [
    {
      command: `uv run python -m tests.e2e_server --port ${port}`,
      cwd: "../backend",
      url: `http://127.0.0.1:${port}/api/health`,
      reuseExistingServer: false,
    },
    ...Object.values(signedInPorts).map((signedIn) => ({
      command: `uv run python -m tests.e2e_server --port ${signedIn} --signed-in`,
      cwd: "../backend",
      url: `http://127.0.0.1:${signedIn}/api/health`,
      reuseExistingServer: false,
    })),
  ],
});
