// SPDX-License-Identifier: AGPL-3.0-or-later
import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { expect, type APIRequestContext, type Locator, type Page } from '@playwright/test'
import {
  getJson,
  type Bucket,
  type RecordingDetail,
  type RecordingRow,
  type ReviewItemList,
  type ReviewQueueSummary,
} from '../helpers'

// Shared by the walkthrough specs (task 10.6). They are order-dependent on one throwaway stack seeded from
// tests/fixtures/walkthrough/notes.json; every expectation is read from that file or from the API, never from the page.

export interface Note {
  file: string
  duration_s: number
  step: string
  text: string[]
  classification: {
    best: string
    confidence: number
    alternatives: { category: string; confidence: number }[]
    proposal?: { name: string; kind: string; description: string }
    rationale: string
  }
}

export const NOTES: Note[] = (
  JSON.parse(readFileSync(new URL('../../../tests/fixtures/walkthrough/notes.json', import.meta.url), 'utf8')) as {
    notes: Note[]
  }
).notes

/** The notes by the role they play in the walkthrough: the recorder file name (the recording's original name). */
export const N = {
  acceptWithFlag: '261102_0815.wav',
  acceptByKey: '261102_1930.wav',
  change: '261103_0710.wav',
  articleHigh1: '261104_1005.wav',
  articleHigh2: '261104_1420.wav',
  articleLow: '261105_0900.wav',
  projectA: '261105_1600.wav',
  projectB: '261106_1100.wav',
  projectDuplicate: '261106_1130.wav',
  acceptNew: '261107_0830.wav',
  rejectNew: '261107_0845.wav',
  discardWithFlag: '261108_1200.wav',
  discardByKey: '261108_1215.wav',
} as const

export const noteOf = (name: string): Note => {
  const note = NOTES.find((n) => n.file.endsWith(`/${name}`))
  if (!note) throw new Error(`no synthetic note ${name} in notes.json`)
  return note
}

/** The bucket the classifier puts a note in: a proposal is `new`, else high from the stack's TAG_T_HIGH of 0.80. */
export const bucketOf = (note: Note): Bucket =>
  note.classification.proposal ? 'new' : note.classification.confidence >= 0.8 ? 'high' : 'low'

export const BUCKETS: Bucket[] = ['high', 'low', 'new']
export const LABEL: Record<Bucket, string> = { high: 'High', low: 'Low', new: 'New' }

// ---------------------------------------------------------------------------------------------------------------------
// API

export async function recordings(request: APIRequestContext): Promise<RecordingRow[]> {
  const page = await getJson<{ items: RecordingRow[] }>(request, '/api/recordings?limit=500')
  return page.items
}

export async function recordingRow(request: APIRequestContext, name: string): Promise<RecordingRow> {
  const row = (await recordings(request)).find((r) => r.original_name === name)
  if (!row) throw new Error(`the stack has no recording named ${name}; was the walkthrough seeded?`)
  return row
}

export async function detailOf(request: APIRequestContext, name: string): Promise<RecordingDetail> {
  const row = await recordingRow(request, name)
  return await getJson<RecordingDetail>(request, `/api/recordings/${row.id}`)
}

export async function queue(request: APIRequestContext, bucket: Bucket): Promise<ReviewItemList> {
  return await getJson<ReviewItemList>(request, `/api/review/items?bucket=${bucket}&limit=200`)
}

export async function summary(request: APIRequestContext): Promise<ReviewQueueSummary> {
  return await getJson<ReviewQueueSummary>(request, '/api/review/summary')
}

/** The pending review item of a recording in a queue, or undefined. */
export async function itemFor(request: APIRequestContext, bucket: Bucket, name: string) {
  const row = await recordingRow(request, name)
  return (await queue(request, bucket)).items.find((i) => i.recording_id === row.id)
}

/** Wait (poll the API) until a condition holds; the worker re-tags and un-discards asynchronously. */
export async function until<T>(
  message: string,
  read: () => Promise<T>,
  ok: (value: T) => boolean,
  timeout = 60_000,
): Promise<void> {
  await expect.poll(async () => ok(await read()), { message, timeout, intervals: [500, 1000, 2000] }).toBe(true)
}

// ---------------------------------------------------------------------------------------------------------------------
// Review page

/** Take the keyboard focus off tabs, links and fields: a shortcut is ignored while one of them has it. */
export async function focusPage(page: Page): Promise<void> {
  await page.evaluate(() => {
    const active = document.activeElement
    if (active instanceof HTMLElement) active.blur()
  })
}

/**
 * Time for a key press or a click that should do nothing to have done it. A negative check cannot wait on a condition;
 * this waits a few frames and a round trip, which is longer than the page needs to start a decision request.
 */
export async function settle(page: Page, request: APIRequestContext): Promise<void> {
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  await page.waitForTimeout(400)
  await summary(request)
}

export const tab = (page: Page, bucket: Bucket): Locator =>
  page.getByRole('tab', { name: new RegExp(`^${LABEL[bucket]}\\b`) })

export const rows = (page: Page): Locator => page.getByRole('list', { name: 'Review items' }).getByRole('listitem')
export const article = (page: Page): Locator => page.getByRole('article', { name: 'Review item' })
export const decision = (page: Page): Locator => page.getByRole('region', { name: 'Decision' })

/** Open `/review` on a queue, with the keyboard focus on the page (not on the tab that was clicked). */
export async function openQueue(page: Page, bucket: Bucket): Promise<void> {
  await page.goto('/review')
  await tab(page, bucket).click()
  await expect(tab(page, bucket)).toHaveAttribute('aria-selected', 'true')
  await focusPage(page)
}

/** Select the pending item of a recording in the open queue and wait for its detail to show. */
export async function selectItem(page: Page, request: APIRequestContext, bucket: Bucket, name: string): Promise<void> {
  const row = await recordingRow(request, name)
  const items = (await queue(request, bucket)).items
  const index = items.findIndex((i) => i.recording_id === row.id)
  expect(index, `${name} is pending in the ${bucket} queue`).toBeGreaterThanOrEqual(0)
  await rows(page).nth(index).getByRole('button').click()
  await expect(article(page).getByRole('heading', { level: 2 })).toHaveText(name)
  await expect(article(page).getByText('Rationale')).toBeVisible()
  await focusPage(page)
}

/** The decision a recording's review history holds, newest first, as the API serves it. */
export async function reviewsOf(request: APIRequestContext, name: string) {
  return (await detailOf(request, name)).reviews
}

/** The first review (the newest) of a recording, failing with its name when it has none. */
export async function lastReview(request: APIRequestContext, name: string) {
  const reviews = await reviewsOf(request, name)
  expect(reviews.length, `${name} has a review`).toBeGreaterThan(0)
  return reviews[0]
}

/** Wait until a recording has a review (the click was saved), then return the newest. */
export async function awaitReview(request: APIRequestContext, name: string, count = 1) {
  await until(`${name} has ${count} review(s)`, () => reviewsOf(request, name), (r) => r.length >= count)
  return await lastReview(request, name)
}

export const percent = (c: number): string => `${Math.round(c * 100)}%`

// ---------------------------------------------------------------------------------------------------------------------
// The throwaway stack's own tools (specs that restart the worker, run `vi` or read the database)

/** The walkthrough's project and port offset (the UI port minus 8080), refusing anything that is not a throwaway stack. */
function stackArgs(): string[] {
  const stack = process.env.WALKTHROUGH_STACK ?? ''
  const offset = Number(new URL(process.env.E2E_BASE_URL ?? '').port) - 8080
  if (!stack || stack === 'voiceintake' || !Number.isInteger(offset) || offset <= 0) {
    throw new Error('needs the walkthrough throwaway stack (WALKTHROUGH_STACK, E2E_BASE_URL)')
  }
  return [new URL('../../../deploy/throwaway-stack.sh', import.meta.url).pathname, '-p', stack, '-o', String(offset)]
}

/** `deploy/throwaway-stack.sh <command> ...` for the walkthrough's project; returns its stdout, throws on a non-zero exit. */
export function stackScript(...args: string[]): string {
  return execFileSync('bash', [...stackArgs(), ...args], { encoding: 'utf8', timeout: 300_000 })
}

/** A read-only query in the stack's own Postgres: the rows as `|`-separated lines (psql -At). */
export function psqlRows(sql: string): string[] {
  const psql = 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -At -c "$0"'
  return stackScript('compose', 'exec', '-T', 'postgres', 'sh', '-c', psql, sql)
    .split('\n')
    .filter((line) => line !== '')
}
