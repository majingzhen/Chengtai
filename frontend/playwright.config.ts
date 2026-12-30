import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  fullyParallel: true,
  timeout: 90_000,
  workers: 4,
  preserveOutput: 'never',
  reporter: 'list',
  use: { browserName: 'chromium', locale: 'zh-CN' },
})
