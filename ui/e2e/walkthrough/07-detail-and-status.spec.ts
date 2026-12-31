// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from '@playwright/test'
import {
  categoryLabel,
  getJson,
  percent,
  watchApiErrors,
  type CategoryList,
  type RecordingDetail,
  type Stats,
} from '../helpers'
import { NOTES, N, detailOf, recordings } from './support'

// UAT M3 step 4 (detail pages and status cards) and M1/M2 status, after every decision of the walkthrough: each
// recording's page shows its suggestions, reviews, assignment and timeline as the API has them, the status cards add
// up to the notes, and the category usage counts equal the decisions.

test.describe.configure({ mode: 'serial' })

async function checkDetailPage(page: import('@playwright/test').Page, d: RecordingDetail): Promise<void> {
  await page.goto(`/recordings/${d.id}`)
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(d.original_name)
  await expect(page.getByTestId(`chip-${d.pipeline_stage}`).first()).toBeVisible()

  // Suggestions: one row per suggestion, newest first, with bucket, category and version, confidence, status.
  const suggestions = page.getByRole('table', { name: 'Suggestions' }).getByTestId('suggestion-row')
  await expect(suggestions, `${d.original_name} suggestions`).toHaveCount(d.suggestions.length)
  for (const [i, s] of d.suggestions.entries()) {
    const row = suggestions.nth(i)
    await expect(row.locator('td').nth(1)).toHaveText(s.bucket ?? '–')
    await expect(row.locator('td').nth(2)).toHaveText(categoryLabel(s.best_category_name, s.best_category_version))
    await expect(row.locator('td').nth(3)).toHaveText(s.confidence == null ? '–' : percent(s.confidence))
    await expect(row.getByTestId(`chip-${s.status}`)).toBeVisible()
    if (s.proposed_category) await expect(row.locator('td').nth(5)).toContainText(s.proposed_category.name)
  }

  // Reviews: action, final category, method, the Transcript problem flag, the note.
  const reviews = page.getByRole('table', { name: 'Reviews' }).getByTestId('review-row')
  if (d.reviews.length === 0) {
    await expect(page.getByRole('region', { name: 'Reviews' })).toContainText('No reviews yet.')
  } else {
    await expect(reviews, `${d.original_name} reviews`).toHaveCount(d.reviews.length)
  }
  for (const [i, r] of d.reviews.entries()) {
    const row = reviews.nth(i)
    await expect(row.locator('td').nth(1)).toContainText(r.action.replaceAll('_', ' '))
    await expect(row.locator('td').nth(2)).toHaveText(categoryLabel(r.final_category_name, r.final_category_version))
    await expect(row.locator('td').nth(3)).toHaveText(r.method ?? '–')
    await expect(row.locator('td').nth(4)).toHaveText(r.transcript_issue ? 'yes' : '–')
    await expect(row.locator('td').nth(5)).toHaveText(r.note ?? '–')
  }

  // Assignment and timeline.
  const assignment = page.getByRole('region', { name: 'Assignment' })
  if (d.assignment) {
    await expect(assignment).toContainText(`${d.assignment.category_name} (v${d.assignment.category_version})`)
  } else {
    await expect(assignment).toContainText('Not assigned to a category.')
  }
  const timeline = page.getByRole('region', { name: 'Timeline' }).getByRole('listitem')
  await expect(timeline).toHaveCount(d.timeline.length)
  for (const event of ['archived', 'job_transcribe_done', 'job_tag_done']) {
    expect(d.timeline.map((e) => e.event), `${d.original_name} timeline`).toContain(event)
  }
  if (d.discarded_at) {
    await expect(page.getByRole('button', { name: 'Un-discard' })).toBeVisible()
  } else {
    await expect(page.getByRole('button', { name: 'Un-discard' })).toHaveCount(0)
  }
}

test('M3 step 4 detail pages: an accepted recording (with the flag and a note)', async ({ page, request }) => {
  const d = await detailOf(request, N.acceptWithFlag)
  expect(d.reviews[0].transcript_issue).toBe(true)
  await checkDetailPage(page, d)
})

test('M3 step 4 detail pages: a changed recording', async ({ page, request }) => {
  const d = await detailOf(request, N.change)
  expect(d.reviews[0].action).toBe('change')
  await checkDetailPage(page, d)
  await expect(page.getByTestId('suggestion-row').first(), 'suggested Journal, final Article').toContainText('Journal (v1)')
  await expect(page.getByRole('region', { name: 'Assignment' })).toContainText('Article (v1)')
})

test('M3 step 4 detail pages: an accept-new, a reject-new, a bulk-accepted and the discarded recording', async ({
  page,
  request,
}) => {
  const problems = watchApiErrors(page)
  const accepted = await detailOf(request, N.acceptNew)
  expect(accepted.reviews[0].action).toBe('accept_new')
  await checkDetailPage(page, accepted)
  await expect(page.getByRole('region', { name: 'Assignment' })).toContainText('Weekly Plans (v1)')
  const rejected = await detailOf(request, N.rejectNew)
  expect(rejected.reviews[0].action).toBe('reject_new')
  await checkDetailPage(page, rejected)
  const bulk = await detailOf(request, N.projectA)
  expect(bulk.reviews[0].method).toBe('bulk')
  await checkDetailPage(page, bulk)
  const discarded = await detailOf(request, N.discardByKey)
  expect(discarded.discarded_at).not.toBeNull()
  await checkDetailPage(page, discarded)
  expect(problems, 'page errors and failed API calls').toEqual([])
})

test('M3 step 4 detail pages: the re-tagged and the un-discarded recordings keep their history', async ({
  page,
  request,
}) => {
  const retagged = await detailOf(request, N.articleHigh2)
  expect(retagged.suggestions.map((s) => s.status).sort(), 'superseded then reviewed').toEqual(['reviewed', 'superseded'])
  await checkDetailPage(page, retagged)
  const undiscarded = await detailOf(request, N.discardWithFlag)
  expect(undiscarded.reviews).toHaveLength(2)
  await checkDetailPage(page, undiscarded)
})

test('M3 step 4 every recording page agrees with the API', async ({ page, request }) => {
  for (const note of NOTES) {
    const name = note.file.split('/')[1]
    await test.step(name, async () => {
      await checkDetailPage(page, await detailOf(request, name))
    })
  }
})

test('M3 step 4 status page: the cards equal /api/stats and add up to the notes', async ({ page, request }) => {
  const problems = watchApiErrors(page)
  await page.goto('/')
  await expect(page.getByTestId('count-reviewed').locator('div').nth(1)).toHaveText(/^\d+$/)
  const stats = await getJson<Stats>(request, '/api/stats')
  expect(stats.pipeline_stages.reviewed, 'every note but one is decided as a category').toBe(NOTES.length - 1)
  expect(stats.pipeline_stages.discarded, 'the keyboard-discarded note stays discarded').toBe(1)
  expect(stats.pipeline_stages.tagged, 'nothing is waiting for review').toBe(0)
  expect(Object.values(stats.pipeline_stages).reduce((a, b) => a + b, 0)).toBe(NOTES.length)
  for (const stage of ['transferred', 'transcribed', 'tagging', 'tagged', 'reviewed', 'discarded']) {
    await expect(page.getByTestId(`count-${stage}`).locator('div').nth(1), `${stage} card`).toHaveText(
      String(stats.pipeline_stages[stage]),
    )
  }
  await expect(page.getByTestId('count-failed').locator('div').nth(1)).toHaveText('0')
  await expect(page.getByTestId('count-archive pending').locator('div').nth(1)).toHaveText('0')
  await page.getByLabel('Stage').selectOption('discarded')
  await expect(page.getByTestId('recording-row')).toHaveCount(1)
  await expect(page.getByTestId('recording-row')).toContainText('Memos')
  await page.getByLabel('Stage').selectOption('reviewed')
  await expect(page.getByTestId('recording-row')).toHaveCount(NOTES.length - 1)
  expect((await recordings(request)).filter((r) => r.pipeline_stage === 'reviewed')).toHaveLength(NOTES.length - 1)
  expect(problems, 'page errors and failed API calls').toEqual([])
})

test('M3 categories page: usage counts equal the decisions, and the accepted new category is listed', async ({
  page,
  request,
}) => {
  await page.goto('/categories')
  const list = await getJson<CategoryList>(request, '/api/categories')
  const usage = Object.fromEntries(list.items.map((c) => [c.name, c.usage_count]))
  expect(usage, 'decisions by category').toEqual({ Journal: 4, Article: 4, VoiceIntake: 3, 'Weekly Plans': 1 })
  const rows = page.getByTestId('category-row')
  await expect(rows).toHaveCount(list.items.length)
  for (const [i, c] of list.items.entries()) {
    await expect(rows.nth(i).locator('td').nth(0)).toHaveText(c.name)
    await expect(rows.nth(i).locator('td').nth(3)).toHaveText(String(c.version))
    await expect(rows.nth(i).locator('td').nth(6), `${c.name} usage`).toHaveText(String(c.usage_count))
  }
  expect(list.items.find((c) => c.name === 'Article')?.version).toBe(2)
  expect(list.items.find((c) => c.name === 'Article')?.flagged_count).toBe(0)
})
