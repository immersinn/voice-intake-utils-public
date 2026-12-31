// SPDX-License-Identifier: AGPL-3.0-or-later
import { execFileSync } from 'node:child_process'
import { expect, test } from '@playwright/test'
import { getJson } from '../helpers'

// Worker status banner (adopt-fluid-speech-pro task 1.11): stop the worker and backdate its heartbeat past the 11 minute
// threshold, the Status page shows the banner on its next poll; start the worker, the banner clears after its start
// write. It runs last in the walkthrough (config guard: a throwaway stack only) because it stops the worker for a while.

const NOT_RUNNING = 'worker not running: new recordings wait in the queue'
// The page polls every UI_POLL_S while jobs are active and every 30 s otherwise (spec "Live updates").
const POLL_WAIT = 60_000

/** `deploy/throwaway-stack.sh compose ...` for the walkthrough's project; the port offset is the UI port minus 8080. */
function compose(...args: string[]): string {
  const stack = process.env.WALKTHROUGH_STACK ?? ''
  const offset = Number(new URL(process.env.E2E_BASE_URL ?? '').port) - 8080
  if (!stack || stack === 'voiceintake' || !Number.isInteger(offset) || offset <= 0) {
    throw new Error('worker banner spec: needs the walkthrough throwaway stack (WALKTHROUGH_STACK, E2E_BASE_URL)')
  }
  return execFileSync(
    'bash',
    [new URL('../../../deploy/throwaway-stack.sh', import.meta.url).pathname, '-p', stack, '-o', String(offset), 'compose', ...args],
    { encoding: 'utf8' },
  )
}

const psql = (sql: string) =>
  compose('exec', '-T', 'postgres', 'sh', '-c', 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -c "$0"', sql)

test.afterAll(() => {
  compose('start', 'worker')
})

test('the Status page shows a banner for a stopped worker and clears it once the worker is back', async ({
  page,
  request,
}) => {
  test.setTimeout(300_000)
  await page.goto('/')
  await expect(page.getByTestId('count-tagging')).toBeVisible()
  await expect(page.getByTestId('worker-banner')).toHaveCount(0)

  compose('stop', 'worker')
  psql("UPDATE worker_status SET last_seen_at = now() - interval '12 minutes'")
  const stale = await getJson<{ worker: { state: string } | null }>(request, '/api/health')
  expect(stale.worker?.state).toBe('stale')

  const banner = page.getByTestId('worker-banner')
  await expect(banner).toBeVisible({ timeout: POLL_WAIT })
  await expect(banner).toHaveAttribute('role', 'status')
  await expect(banner).toContainText(NOT_RUNNING)

  compose('start', 'worker')
  await expect(banner).toBeHidden({ timeout: 120_000 })
  const ok = await getJson<{ worker: { state: string; stt_state: string | null } | null }>(request, '/api/health')
  expect(ok.worker?.state).toBe('ok')
  expect(ok.worker?.stt_state).toBe('ready')
})
