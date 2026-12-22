// npm run test:browser
const { defineConfig } = require("playwright/test");

const port = process.env.PORT || 8765;
module.exports = defineConfig({
  testDir: __dirname,
  outputDir: "../../test-results",
  timeout: 45000,
  expect: { timeout: 10000 },
  workers: 3,
  fullyParallel: true,
  reporter: "list",
  use: { baseURL: `http://127.0.0.1:${port}`, viewport: { width: 1440, height: 900 }, screenshot: "only-on-failure" },
  webServer: {
    command: `${process.env.PYTHON || "python"} ${__dirname}/serve.py ${port}`,
    url: `http://127.0.0.1:${port}/api/health`,
    timeout: 30000,
  },
});
