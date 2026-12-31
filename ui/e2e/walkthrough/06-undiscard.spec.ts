// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from '@playwright/test'
import { watchApiErrors } from '../helpers'
import { N, article, awaitReview, decision, detailOf, itemFor, openQueue, selectItem, summary, until } from './support'

// UAT M3 step 4 and design row 59: un-discard returns the recording to review with a new pending suggestion, the discard
// is marked undone, and the recording can then be decided again (it is not stuck at `transcribed`).

test.describe.configure({ mode: 'serial' })

test('M3 step 4 a discarded recording shows its discard (flag and note) and offers Un-discard', async ({
  page,
  request,
}) => {
  const detail = await detailOf(request, N.discardWithFlag)
  expect(detail.discarded_at).not.toBeNull()
  await page.goto(`/recordings/${detail.id}`)
  await expect(page.getByText(/^Discarded /)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Un-discard' })).toBeVisible()
  const review = page.getByRole('table', { name: 'Reviews' }).getByTestId('review-row')
  await expect(review).toHaveCount(1)
  await expect(review).toContainText('discard')
  await expect(review).toContainText('yes')
  await expect(review).toContainText('Walkthrough: a microphone test, nothing to keep.')
  await expect(review.locator('td').nth(2), 'a discard has no final category').toHaveText('–')
  await expect(page.getByRole('region', { name: 'Assignment' })).toContainText('Not assigned to a category.')
})

test('M3 step 4 Un-discard: the recording gets a new pending suggestion and the discard reads as undone', async ({
  page,
  request,
}) => {
  const problems = watchApiErrors(page)
  const before = await detailOf(request, N.discardWithFlag)
  await page.goto(`/recordings/${before.id}`)
  await page.getByRole('button', { name: 'Un-discard' }).click()

  await expect(page.getByRole('button', { name: 'Un-discard' })).toHaveCount(0)
  await until(
    'a new pending suggestion exists',
    async () => await detailOf(request, N.discardWithFlag),
    (d) => d.pending_suggestion_id !== null && d.suggestions.some((s) => s.status === 'pending'),
  )
  const after = await detailOf(request, N.discardWithFlag)
  expect(after.discarded_at, 'no longer discarded').toBeNull()
  expect(after.pipeline_stage, 'back at tagged, not stuck at transcribed').toBe('tagged')
  expect(after.suggestions.length, 'the old suggestion plus a new one').toBe(before.suggestions.length + 1)
  expect(after.reviews[0].undone_at, 'the discard review is marked undone').not.toBeNull()
  expect(after.assignment, 'no category until it is decided again').toBeNull()
  expect(after.timeline.map((e) => e.event)).toContain('undiscarded')

  await page.reload()
  const review = page.getByRole('table', { name: 'Reviews' }).getByTestId('review-row')
  await expect(review.first()).toContainText('discard (undone')
  await expect(page.getByRole('region', { name: 'Timeline' })).toContainText('undiscarded')
  const suggestions = page.getByRole('table', { name: 'Suggestions' }).getByTestId('suggestion-row')
  await expect(suggestions).toHaveCount(after.suggestions.length)
  await expect(suggestions.filter({ has: page.getByTestId('chip-pending') }).getByRole('link', { name: 'review' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Assignment' })).toContainText('Not assigned to a category.')
  expect(problems, 'page errors and failed API calls').toEqual([])
})

test('M3 step 4 the un-discarded recording is back in the review queue and can be decided again', async ({
  page,
  request,
}) => {
  const item = await itemFor(request, 'low', N.discardWithFlag)
  expect(item, 'it is pending in the Low queue (fake classifier: 50 %)').toBeDefined()
  expect((await summary(request)).pending.low).toBe(1)

  await openQueue(page, 'low')
  await selectItem(page, request, 'low', N.discardWithFlag)
  await expect(article(page).getByText('Current assignment').locator('xpath=following-sibling::dd[1]')).toHaveText('none')
  await decision(page).getByLabel('Change to category').selectOption({ label: 'Journal' })
  await decision(page).getByLabel('Note', { exact: true }).fill('Walkthrough: decided again after the un-discard.')
  await decision(page).getByRole('button', { name: 'Change', exact: true }).click()

  const review = await awaitReview(request, N.discardWithFlag, 2)
  expect(review.action).toBe('change')
  expect(review.final_category_name).toBe('Journal')
  const detail = await detailOf(request, N.discardWithFlag)
  expect(detail.assignment?.category_name).toBe('Journal')
  expect(detail.pipeline_stage).toBe('reviewed')
  expect(detail.discarded_at).toBeNull()
  expect(detail.reviews, 'the undone discard and the new decision').toHaveLength(2)
  expect((await summary(request)).pending).toEqual({ high: 0, low: 0, new: 0 })

  await page.goto(`/recordings/${detail.id}`)
  await expect(page.getByRole('region', { name: 'Assignment' })).toContainText('Journal (v1)')
  await expect(page.getByRole('table', { name: 'Reviews' }).getByTestId('review-row')).toHaveCount(2)
})
