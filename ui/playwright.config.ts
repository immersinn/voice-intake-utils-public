// SPDX-License-Identifier: AGPL-3.0-or-later
import { defineConfig } from '@playwright/test'
import { BASE_URL } from './e2e/env'

// End-to-end checks against the running stack (`make compose-up`), read-only: they never click Retry or Un-discard.
// Local runs use the system Chrome (no browser download); PW_CHANNEL overrides it, and an empty value means the
// bundled Chromium from `npx playwright install chromium`.
export default defineConfig({
  testDir: 'e2e',
  // The walkthrough and fresh specs decide, edit and un-discard: they have their own config and run only on a throwaway stack.
  // Playwright specs only: `*.test.ts` under e2e/ are Vitest unit tests (e2e/throwaway-guard.test.ts)
  testMatch: '**/*.spec.ts',
  testIgnore: ['walkthrough/**', 'fresh/**'],
  // One browser at a time: the checks share one live stack and one audio device.
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 60_000,
  reporter: [['list']],
  // Under node_modules so the git-ignored folder keeps test results out of the working tree.
  outputDir: 'node_modules/.tmp/e2e-results',
  use: {
    baseURL: BASE_URL,
    channel: process.env.PW_CHANNEL ?? 'chrome',
    trace: 'retain-on-failure',
  },
})
