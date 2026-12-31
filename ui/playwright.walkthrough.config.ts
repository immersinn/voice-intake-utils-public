// SPDX-License-Identifier: AGPL-3.0-or-later
import { defineConfig } from '@playwright/test'
import { assertThrowawayTarget } from './e2e/throwaway-guard'

// The UAT walkthrough (task 10.6): specs that press decision keys, click decision controls, edit categories and
// un-discard. They must never run against the live stack, so this config refuses unless `deploy/walkthrough.sh` set
// WALKTHROUGH_STACK to the name of its throwaway Compose project, and the URL's port
// must be one the project's own `ui` container publishes (e2e/throwaway-guard.ts): the live UI's port is configurable.
const stack = process.env.WALKTHROUGH_STACK ?? ''
const baseURL = process.env.E2E_BASE_URL ?? ''
assertThrowawayTarget(
  stack,
  baseURL,
  'run them with `make walkthrough` (deploy/walkthrough.sh), which sets WALKTHROUGH_STACK',
)

// Serial and order-dependent: one stack, one worker, and the first failure stops the run (later steps need its state).
export default defineConfig({
  testDir: 'e2e/walkthrough',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  maxFailures: 1,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  reporter: [['list']],
  outputDir: 'node_modules/.tmp/walkthrough-results',
  use: {
    baseURL,
    channel: process.env.PW_CHANNEL ?? 'chrome',
    trace: 'retain-on-failure',
  },
})
