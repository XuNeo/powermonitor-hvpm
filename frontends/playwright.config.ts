import { defineConfig } from "@playwright/test";
import { existsSync } from "node:fs";
export default defineConfig({
  testDir: "./tests",
  testMatch: "*.spec.ts",
  workers: 1,
  use: {
    baseURL: "http://127.0.0.1:4178",
    viewport: { width: 1366, height: 900 },
    launchOptions: {
      executablePath:
        process.env.CHROME_BIN ||
        (existsSync("/opt/google/chrome/chrome") ? "/opt/google/chrome/chrome" : undefined),
    },
  },
  webServer: {
    command: "npm run build && npm exec vite -- preview --host 127.0.0.1 --port 4178 --strictPort",
    url: "http://127.0.0.1:4178",
    reuseExistingServer: false,
  },
});
