// SPDX-License-Identifier: AGPL-3.0-or-later
import { defineConfig } from '@playwright/test'
import { assertThrowawayTarget } from './e2e/throwaway-guard'

// The real-speech specs of the fresh-run (task 10.11): accept, change and discard real recordings. They must never run
// against the live stack, so this config refuses unless `deploy/fresh-run.sh` set FRESH_STACK to the name of its
// throwaway Compose project, and the URL's port
// must be one the project's own `ui` container publishes (e2e/throwaway-guard.ts): the live UI's port is configurable.
const stack = process.env.FRESH_STACK ?? ''
const baseURL = process.env.E2E_BASE_URL ?? ''
assertThrowawayTarget(stack, baseURL, 'run them with `make fresh-run` (deploy/fresh-run.sh), which sets FRESH_STACK')

// Serial and order-dependent: one stack, one worker, and the first failure stops the run (later steps need its state).
// The specs never print transcript text: they assert on counts, timestamps and flags only.
export default defineConfig({
  testDir: 'e2e/fresh',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  maxFailures: 1,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  reporter: [['list']],
  outputDir: 'node_modules/.tmp/fresh-results',
  use: {
    baseURL,
    channel: process.env.PW_CHANNEL ?? 'chrome',
    trace: 'retain-on-failure',
  },
})
