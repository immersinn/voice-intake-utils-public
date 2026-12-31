// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from '@playwright/test'
import { watchApiErrors } from '../helpers'
import {
  N,
  article,
  awaitReview,
  decision,
  detailOf,
  focusPage,
  openQueue,
  queue,
  reviewsOf,
  rows,
  selectItem,
  settle,
  summary,
} from './support'

// UAT M3 step 2, keyboard part: `j` and `k` move through the list, typing `a`, `c` or `d` in the note decides nothing,
// `c` focuses the category picker, the "Keyboard shortcuts" box turns them off, and `a` and `d` decide.

test.describe.configure({ mode: 'serial' })

const current = (page: import('@playwright/test').Page) => rows(page).getByRole('button')

test('M3 step 2 shortcuts: j and k move the selection through the High queue', async ({ page, request }) => {
  const high = (await queue(request, 'high')).items
  await openQueue(page, 'high')
  await expect(rows(page)).toHaveCount(high.length)
  await expect(current(page).nth(0)).toHaveAttribute('aria-current', 'true')
  const first = await article(page).getByRole('heading', { level: 2 }).innerText()
  await page.keyboard.press('j')
  await expect(current(page).nth(1)).toHaveAttribute('aria-current', 'true')
  await expect(current(page).nth(0)).not.toHaveAttribute('aria-current', 'true')
  await expect(article(page).getByRole('heading', { level: 2 })).not.toHaveText(first)
  await page.keyboard.press('k')
  await expect(current(page).nth(0)).toHaveAttribute('aria-current', 'true')
  await expect(article(page).getByRole('heading', { level: 2 })).toHaveText(first)
})

test('M3 step 2 shortcuts: typing a, c, d, j and k in the note decides nothing and moves nothing', async ({
  page,
  request,
}) => {
  const problems = watchApiErrors(page)
  const before = await summary(request)
  await openQueue(page, 'high')
  await selectItem(page, request, 'high', N.acceptByKey)
  const note = decision(page).getByLabel('Note', { exact: true })
  await note.click()
  await note.pressSequentially('a c d j k typed, not shortcuts')
  await expect(note).toHaveValue('a c d j k typed, not shortcuts')
  await settle(page, request)
  await expect(article(page).getByRole('heading', { level: 2 })).toHaveText(N.acceptByKey)
  expect(await reviewsOf(request, N.acceptByKey), 'no decision was made by typing').toHaveLength(0)
  expect(await summary(request), 'the queues are unchanged').toEqual(before)
  await expect(decision(page).getByRole('button', { name: 'Accept', exact: true })).toBeEnabled()
  expect(problems, 'page errors and failed API calls').toEqual([])
})

test('M3 step 2 shortcuts: c focuses the category picker', async ({ page, request }) => {
  await openQueue(page, 'high')
  await selectItem(page, request, 'high', N.acceptByKey)
  await page.keyboard.press('c')
  await expect(decision(page).getByLabel('Change to category')).toBeFocused()
  expect(await reviewsOf(request, N.acceptByKey), 'c decides nothing').toHaveLength(0)
})

test('M3 step 2 shortcuts: the Keyboard shortcuts box turns them off, and on again', async ({ page, request }) => {
  await openQueue(page, 'high')
  await selectItem(page, request, 'high', N.acceptByKey)
  const box = page.getByRole('checkbox', { name: /Keyboard shortcuts/ })
  await expect(box).toBeChecked()
  await box.uncheck()
  await focusPage(page)
  await page.keyboard.press('a')
  await settle(page, request)
  expect(await reviewsOf(request, N.acceptByKey), 'a does nothing while shortcuts are off').toHaveLength(0)
  await box.check()
  await focusPage(page)
})

test('M3 step 2 shortcuts: a accepts the selected item and keeps the note typed for it', async ({ page, request }) => {
  await openQueue(page, 'high')
  await selectItem(page, request, 'high', N.acceptByKey)
  const note = decision(page).getByLabel('Note', { exact: true })
  await note.fill('a c d j k typed, not shortcuts')
  await focusPage(page)
  await page.keyboard.press('a')
  const review = await awaitReview(request, N.acceptByKey)
  expect(review.action).toBe('accept')
  expect(review.method).toBe('single')
  expect(review.final_category_name).toBe('Journal')
  expect(review.transcript_issue).toBe(false)
  expect(review.note).toBe('a c d j k typed, not shortcuts')
  await expect(rows(page).filter({ hasText: N.acceptByKey })).toHaveCount(0)
  expect((await detailOf(request, N.acceptByKey)).assignment?.category_name).toBe('Journal')
})

test('M3 step 2 shortcuts: d discards the selected item', async ({ page, request }) => {
  await openQueue(page, 'low')
  await selectItem(page, request, 'low', N.discardByKey)
  await page.keyboard.press('d')
  const review = await awaitReview(request, N.discardByKey)
  expect(review.action).toBe('discard')
  expect(review.method).toBe('single')
  expect(review.final_category_name ?? null, 'a discard has no category').toBeNull()
  const detail = await detailOf(request, N.discardByKey)
  expect(detail.discarded_at, 'the recording is discarded').not.toBeNull()
  expect(detail.pipeline_stage).toBe('discarded')
})
