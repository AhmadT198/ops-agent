import { defineConfig } from "@playwright/test";

// Needs the local stack: `make up && make migrate && make api`, and the web app on :3000.
// No AI key is needed (or used, if the API has none): runs use the recorded run.
export default defineConfig({
  testDir: "e2e",
  timeout: 45_000,
  expect: { timeout: 15_000 },
  workers: 2,
  reporter: [["list"]],
  use: { baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3000", trace: "retain-on-failure" },
});
