// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from '@playwright/test'
import { getJson, watchApiErrors, type RecordingDetail, type Stats, type TranscriptDetail } from '../helpers'
import {
  article,
  awaitReview,
  decision,
  detailOf,
  itemFor,
  openQueue,
  recordingRow,
  selectItem,
  summary,
} from '../walkthrough/support'
import { ACCEPTED, CHANGED, DISCARDED, EXPECTED_BUCKET, RECORDINGS } from './support'

// The real-speech part of the fresh-run (task 10.11, round 15 Q1 and Q2): four real recordings transcribed by the real
// Parakeet model and tagged by the fake model. Order-dependent and mutating: it runs after `make test-live` and
// `make e2e`. Nothing asserts, prints or interpolates the transcript's words (ADR-0016, personal notes): only counts,
// timestamps, flags and names.

test.describe.configure({ mode: 'serial' })

test('every recording is done and tagged, one pending item each in its expected queue', async ({ request }) => {
  const sum = await summary(request)
  const expected = { high: 0, low: 0, new: 0 }
  for (const name of RECORDINGS) {
    const detail = await detailOf(request, name)
    expect(detail.pipeline_stage, `${name} stage`).toBe('tagged')
    expect(detail.done_transcript_id, `${name} has a done transcript`).not.toBeNull()
    expect(detail.transcripts[0].engine, `${name} was transcribed by the real engine`).not.toBe('fake')
    expected[EXPECTED_BUCKET[name]] += 1
    const item = await itemFor(request, EXPECTED_BUCKET[name], name)
    expect(item, `${name} is pending in the ${EXPECTED_BUCKET[name]} queue`).toBeDefined()
  }
  expect(sum.pending, 'the queues hold exactly these recordings').toEqual(expected)
})

for (const name of RECORDINGS) {
  test(`${name}: the detail page shows a transcript with timestamped segments`, async ({ page, request }) => {
    const problems = watchApiErrors(page)
    const detail = await detailOf(request, name)
    const current = detail.transcripts.find((t) => t.status === 'done')
    expect(current, 'a done transcript').toBeDefined()
    if (!current) return
    const transcript = await getJson<TranscriptDetail>(request, `/api/transcripts/${current.id}`)
    expect(transcript.segments.length, 'segments in the sidecar').toBeGreaterThan(0)
    expect(
      transcript.segments.some((s) => s.text.trim().length > 0),
      'some segment has text',
    ).toBe(true)

    await page.goto(`/recordings/${detail.id}`)
    const panel = page.getByRole('region', { name: 'Transcript', exact: true })
    await expect(panel.getByTestId('chip-done')).toBeVisible()
    const items = panel.getByRole('list', { name: 'Segments' }).getByRole('listitem')
    await expect(items).toHaveCount(transcript.segments.length)
    // Only booleans leave the page, so a failure cannot echo the words.
    const shapes = await items.evaluateAll((els) =>
      els.map((el) => {
        const match = /^\[(?:\d+:)?\d{2}:\d{2}\]\s*(.*)$/s.exec((el.textContent ?? '').trim())
        return { stamped: match !== null, hasText: match !== null && match[1].trim().length > 0 }
      }),
    )
    expect(
      shapes.every((s) => s.stamped),
      'every segment starts with a [MM:SS] timestamp',
    ).toBe(true)
    expect(
      shapes.some((s) => s.hasText),
      'the transcript text is not empty',
    ).toBe(true)
    expect(problems, 'page errors and failed API calls').toEqual([])
  })
}

test('accept one recording: the review and its assignment are stored', async ({ page, request }) => {
  const bucket = EXPECTED_BUCKET[ACCEPTED]
  const item = await itemFor(request, bucket, ACCEPTED)
  expect(item?.best_category_name, 'the suggestion names a category').toBeTruthy()
  await openQueue(page, bucket)
  await selectItem(page, request, bucket, ACCEPTED)
  await decision(page).getByRole('button', { name: 'Accept', exact: true }).click()
  const review = await awaitReview(request, ACCEPTED)
  expect(review.action).toBe('accept')
  expect(review.final_category_name).toBe(item?.best_category_name)
  const detail = await detailOf(request, ACCEPTED)
  expect(detail.pipeline_stage).toBe('reviewed')
  expect(detail.assignment?.category_name).toBe(review.final_category_name)
  expect(detail.discarded_at).toBeNull()
})

test('change one recording to another category', async ({ page, request }) => {
  const bucket = EXPECTED_BUCKET[CHANGED]
  const item = await itemFor(request, bucket, CHANGED)
  const suggested = item?.best_category_name
  const target = suggested === 'Article' ? 'Journal' : 'Article'
  await openQueue(page, bucket)
  await selectItem(page, request, bucket, CHANGED)
  await decision(page).getByLabel('Change to category').selectOption({ label: target })
  await decision(page).getByRole('button', { name: 'Change', exact: true }).click()
  const review = await awaitReview(request, CHANGED)
  expect(review.action).toBe('change')
  expect(review.final_category_name).toBe(target)
  const detail = await detailOf(request, CHANGED)
  expect(detail.pipeline_stage).toBe('reviewed')
  expect(detail.assignment?.category_name).toBe(target)
})

test('discard one recording', async ({ page, request }) => {
  const bucket = EXPECTED_BUCKET[DISCARDED]
  await openQueue(page, bucket)
  await selectItem(page, request, bucket, DISCARDED)
  await expect(article(page).getByRole('heading', { level: 2 })).toHaveText(DISCARDED)
  await decision(page).getByRole('button', { name: 'Discard', exact: true }).click()
  const review = await awaitReview(request, DISCARDED)
  expect(review.action).toBe('discard')
  const detail = await detailOf(request, DISCARDED)
  expect(detail.discarded_at).not.toBeNull()
  expect(detail.assignment, 'a discard assigns no category').toBeNull()
})

test('the status cards agree with /api/stats and with the decisions', async ({ page, request }) => {
  const problems = watchApiErrors(page)
  await page.goto('/')
  await expect(page.getByTestId('count-reviewed').locator('div').nth(1)).toHaveText(/^\d+$/)
  const stats = await getJson<Stats>(request, '/api/stats')
  expect(stats.pipeline_stages.reviewed, 'one accepted, one changed').toBe(2)
  expect(stats.pipeline_stages.discarded, 'one discarded').toBe(1)
  expect(stats.pipeline_stages.tagged, 'one recording still waits for review').toBe(RECORDINGS.length - 3)
  expect(Object.values(stats.pipeline_stages).reduce((a, b) => a + b, 0)).toBe(RECORDINGS.length)
  for (const stage of ['transferred', 'transcribed', 'tagging', 'tagged', 'reviewed', 'discarded']) {
    await expect(page.getByTestId(`count-${stage}`).locator('div').nth(1), `${stage} card`).toHaveText(
      String(stats.pipeline_stages[stage]),
    )
  }
  const row: RecordingDetail = await getJson<RecordingDetail>(request, `/api/recordings/${(await recordingRow(request, ACCEPTED)).id}`)
  expect(row.pipeline_stage).toBe('reviewed')
  expect(problems, 'page errors and failed API calls').toEqual([])
})
