import { defineConfig, devices } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: true,
  reporter: "list",
  use: {
    ...devices["Desktop Chrome"],
    baseURL: "http://127.0.0.1:3101",
    timezoneId: "America/New_York", // Times must follow the organisation, not the browser.
    trace: "retain-on-failure",
  },
  webServer: {
    command: "node node_modules/next/dist/bin/next build && node node_modules/next/dist/bin/next start -p 3101",
    url: "http://127.0.0.1:3101/login",
    // Nothing listens here: a request the mock misses fails instead of reaching a real backend.
    env: { API_URL: "http://127.0.0.1:9", NEXT_DIST_DIR: ".next-e2e" },
    reuseExistingServer: false,
    timeout: 240_000,
  },
});
