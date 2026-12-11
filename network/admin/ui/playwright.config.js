import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './tests',
  testMatch: '*.spec.js',
  use: { baseURL: 'http://127.0.0.1:8079', viewport: { width: 1440, height: 1000 }, trace: 'retain-on-failure',
    launchOptions: { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE } },
  webServer: { command: 'uv run python admin/ui/tests/serve.py', cwd: '../..', url: 'http://127.0.0.1:8079/healthz', reuseExistingServer: false },
});
