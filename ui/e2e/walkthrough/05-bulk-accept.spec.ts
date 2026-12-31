// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from '@playwright/test'
import { watchApiErrors } from '../helpers'
import {
  N,
  article,
  awaitReview,
  decision,
  detailOf,
  itemFor,
  openQueue,
  queue,
  rows,
  selectItem,
  settle,
  summary,
  tab,
  until,
} from './support'

// UAT M3 step 2, "Accept all shown": the confirmation (cancelled, then confirmed), the count of accepted and skipped
// items, the `bulk` method on the reviews, the flagged item that is skipped, and the last two items decided by hand.

test.describe.configure({ mode: 'serial' })

const BULK = [N.articleHigh1, N.projectA, N.projectB, N.projectDuplicate]

test('M3 step 2 bulk accept: Cancel in the confirmation accepts nothing', async ({ page, request }) => {
  const before = await summary(request)
  expect(before.pending.high, 'five High items wait, one of them flagged').toBe(5)
  await openQueue(page, 'high')
  await page.getByRole('button', { name: 'Accept all shown' }).click()
  const confirm = page.getByRole('group', { name: 'Confirm bulk accept' })
  await expect(confirm).toContainText('Accept the 5 shown high-confidence items as suggested?')
  // Shortcuts are off while the confirmation is open: a stray `a` must not accept the selected item.
  await page.keyboard.press('a')
  await settle(page, request)
  expect(await summary(request), 'a did nothing behind the confirmation').toEqual(before)
  await confirm.getByRole('button', { name: 'Cancel' }).click()
  await expect(confirm).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Accept all shown' })).toBeEnabled()
  expect(await summary(request), 'nothing was accepted').toEqual(before)
  await expect(rows(page)).toHaveCount(5)
})

test('M3 step 2 bulk accept: Confirm accepts the unflagged items and reports the skipped one', async ({
  page,
  request,
}) => {
  const problems = watchApiErrors(page)
  const items = (await queue(request, 'high')).items
  const flagged = items.filter((i) => i.category_edited)
  expect(flagged.map((i) => i.original_name), 'the second Article note is still flagged').toEqual([N.articleHigh2])
  const acceptable = items.length - flagged.length

  await openQueue(page, 'high')
  await page.getByRole('button', { name: 'Accept all shown' }).click()
  await page.getByRole('button', { name: 'Confirm accept all' }).click()
  await expect(page.getByText(`Accepted ${acceptable}, skipped ${flagged.length}.`)).toBeVisible()

  for (const name of BULK) {
    const review = await awaitReview(request, name)
    expect(review.action, name).toBe('accept')
    expect(review.method, `${name} was accepted in bulk`).toBe('bulk')
    expect(review.final_category_name, `${name} got the suggested category`).toBe(
      (await detailOf(request, name)).suggestions.find((s) => s.status === 'reviewed')?.best_category_name,
    )
  }
  const skipped = await itemFor(request, 'high', N.articleHigh2)
  expect(skipped?.category_edited, 'the flagged item is still pending and flagged').toBe(true)
  expect((await detailOf(request, N.articleHigh2)).reviews).toHaveLength(0)
  await expect(rows(page)).toHaveCount(1)
  expect(problems, 'page errors and failed API calls').toEqual([])
})

test('M3 step 2 the skipped flagged item: Re-tag it, then Accept it', async ({ page, request }) => {
  const old = await itemFor(request, 'high', N.articleHigh2)
  await openQueue(page, 'high')
  await selectItem(page, request, 'high', N.articleHigh2)
  await article(page).getByRole('button', { name: 'Re-tag', exact: true }).click()
  await until(
    'the re-tagged suggestion replaced the flagged one',
    async () => await itemFor(request, 'high', N.articleHigh2),
    (i) => i !== undefined && i.id !== old?.id && !i.category_edited,
  )
  // The tab counts and the list poll on their own timer (every 30 s while no job is active, `IDLE_POLL_MS` in
  // src/api/hooks.ts, longer than the 15 s expect timeout): reload so both show the new suggestion, not the superseded one.
  await openQueue(page, 'high')
  await expect(tab(page, 'high')).not.toContainText('flagged')
  await selectItem(page, request, 'high', N.articleHigh2)
  await decision(page).getByRole('button', { name: 'Accept', exact: true }).click()
  const review = await awaitReview(request, N.articleHigh2)
  expect(review.action).toBe('accept')
  expect(review.method).toBe('single')
  expect(review.final_category_name).toBe('Article')
  expect((await detailOf(request, N.articleHigh2)).suggestions.find((s) => s.status === 'reviewed')?.best_category_version).toBe(2)
})

test('M3 step 2 the last pending item is accepted; every queue is empty', async ({ page, request }) => {
  await openQueue(page, 'low')
  await selectItem(page, request, 'low', N.articleLow)
  await decision(page).getByRole('button', { name: 'Accept', exact: true }).click()
  const review = await awaitReview(request, N.articleLow)
  expect(review.action).toBe('accept')
  expect(review.final_category_name).toBe('Article')

  const sum = await summary(request)
  expect(sum.pending, 'everything is decided').toEqual({ high: 0, low: 0, new: 0 })
  expect(sum.flagged).toEqual({ high: 0, low: 0, new: 0 })
  for (const bucket of ['high', 'low', 'new'] as const) {
    await tab(page, bucket).click()
    await expect(page.getByText('Nothing to review in this queue.')).toBeVisible()
  }
  await expect(page.getByRole('button', { name: 'Accept all shown' })).toHaveCount(0)
})
