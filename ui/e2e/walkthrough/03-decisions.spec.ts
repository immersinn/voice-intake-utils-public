// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from '@playwright/test'
import { getJson, watchApiErrors, type CategoryList } from '../helpers'
import {
  N,
  article,
  awaitReview,
  decision,
  detailOf,
  openQueue,
  noteOf,
  rows,
  selectItem,
  summary,
} from './support'

// UAT M3 step 2, button part: Accept, Change, Accept new, Reject new and Discard, with the "Transcript problem" box and
// a note. Each test checks the review the API stored and that the item left its queue.

test.describe.configure({ mode: 'serial' })

const FLAG_NOTE = 'Walkthrough: one word sounds wrong near the start.'
const categories = async (request: import('@playwright/test').APIRequestContext) =>
  (await getJson<CategoryList>(request, '/api/categories')).items

test('M3 step 2 Accept (button) with the Transcript problem box and a note', async ({ page, request }) => {
  const problems = watchApiErrors(page)
  const pendingBefore = (await summary(request)).pending.high
  await openQueue(page, 'high')
  await selectItem(page, request, 'high', N.acceptWithFlag)
  await decision(page).getByRole('checkbox', { name: 'Transcript problem' }).check()
  await decision(page).getByLabel('Note', { exact: true }).fill(FLAG_NOTE)
  await decision(page).getByRole('button', { name: 'Accept', exact: true }).click()

  const review = await awaitReview(request, N.acceptWithFlag)
  expect(review.action).toBe('accept')
  expect(review.method, 'a single decision').toBe('single')
  expect(review.transcript_issue, 'the Transcript problem box was ticked').toBe(true)
  expect(review.note).toBe(FLAG_NOTE)
  expect(review.final_category_name).toBe(noteOf(N.acceptWithFlag).classification.best)
  const detail = await detailOf(request, N.acceptWithFlag)
  expect(detail.assignment?.category_name).toBe('Journal')
  expect(detail.pipeline_stage).toBe('reviewed')
  await expect(rows(page).filter({ hasText: N.acceptWithFlag })).toHaveCount(0)
  await expect(article(page).getByRole('heading', { level: 2 }), 'the next item is selected').not.toHaveText(
    N.acceptWithFlag,
  )
  await expect(decision(page).getByLabel('Note', { exact: true }), 'the decision panel starts empty').toHaveValue('')
  await expect(decision(page).getByRole('checkbox', { name: 'Transcript problem' })).not.toBeChecked()
  expect((await summary(request)).pending.high, 'one fewer in High').toBe(pendingBefore - 1)
  expect(problems, 'page errors and failed API calls').toEqual([])
})

test('M3 step 2 Change: pick another category, press Change, with a note', async ({ page, request }) => {
  await openQueue(page, 'low')
  await selectItem(page, request, 'low', N.change)
  await decision(page).getByLabel('Change to category').selectOption({ label: 'Article' })
  await decision(page).getByLabel('Note', { exact: true }).fill('Walkthrough: this is an article idea.')
  await decision(page).getByRole('button', { name: 'Change', exact: true }).click()

  const review = await awaitReview(request, N.change)
  expect(review.action).toBe('change')
  expect(review.method).toBe('single')
  expect(review.final_category_name, 'the classifier said Journal').toBe('Article')
  expect(review.transcript_issue).toBe(false)
  expect(review.note).toBe('Walkthrough: this is an article idea.')
  expect((await detailOf(request, N.change)).assignment?.category_name).toBe('Article')
  await expect(rows(page).filter({ hasText: N.change })).toHaveCount(0)
})

test('M3 step 2 Accept new: the proposal is prefilled, edit its name, then accept', async ({ page, request }) => {
  const proposal = noteOf(N.acceptNew).classification.proposal
  expect(proposal).toBeDefined()
  if (!proposal) return
  expect((await categories(request)).map((c) => c.name).sort(), 'only the seed categories exist').toEqual([
    'Article',
    'Journal',
    'VoiceIntake',
  ])
  const before = (await categories(request)).length
  await openQueue(page, 'new')
  await selectItem(page, request, 'new', N.acceptNew)
  await expect(article(page).getByText('Proposed new category')).toBeVisible()
  const form = page.getByRole('form', { name: 'Accept new category' })
  await expect(form.getByLabel('New category name')).toHaveValue(proposal.name)
  await expect(form.getByLabel('New category kind')).toHaveValue(proposal.kind)
  await expect(form.getByLabel('New category description')).toHaveValue(proposal.description)
  await form.getByLabel('New category name').fill('Weekly Plans')
  await form.getByRole('button', { name: 'Accept new' }).click()

  const review = await awaitReview(request, N.acceptNew)
  expect(review.action).toBe('accept_new')
  expect(review.final_category_name, 'the edited name, not the proposal').toBe('Weekly Plans')
  const after = await categories(request)
  expect(after, 'one category was created').toHaveLength(before + 1)
  const created = after.find((c) => c.name === 'Weekly Plans')
  expect(created?.kind).toBe(proposal.kind)
  expect(created?.description).toBe(proposal.description)
  expect(created?.version).toBe(1)
  expect(created?.origin, 'created from a proposal, not seeded').not.toBe('seed')
  expect((await detailOf(request, N.acceptNew)).assignment?.category_name).toBe('Weekly Plans')
})

test('M3 step 2 Reject new: use an existing category instead; no category is created', async ({ page, request }) => {
  const before = (await categories(request)).length
  await openQueue(page, 'new')
  await selectItem(page, request, 'new', N.rejectNew)
  await decision(page).getByLabel('Use existing category instead').selectOption({ label: 'Journal' })
  await decision(page).getByRole('button', { name: 'Reject new' }).click()

  const review = await awaitReview(request, N.rejectNew)
  expect(review.action).toBe('reject_new')
  expect(review.final_category_name).toBe('Journal')
  const after = await categories(request)
  expect(after, 'the proposal was not made a category').toHaveLength(before)
  expect(after.map((c) => c.name)).not.toContain('Garden Log')
  expect((await detailOf(request, N.rejectNew)).assignment?.category_name).toBe('Journal')
  await expect(rows(page)).toHaveCount(0)
  await expect(page.getByText('Nothing to review in this queue.')).toBeVisible()
})

test('M3 step 2 Discard (button) with the Transcript problem box and a note', async ({ page, request }) => {
  await openQueue(page, 'low')
  await selectItem(page, request, 'low', N.discardWithFlag)
  await decision(page).getByRole('checkbox', { name: 'Transcript problem' }).check()
  await decision(page).getByLabel('Note', { exact: true }).fill('Walkthrough: a microphone test, nothing to keep.')
  await decision(page).getByRole('button', { name: 'Discard', exact: true }).click()

  const review = await awaitReview(request, N.discardWithFlag)
  expect(review.action).toBe('discard')
  expect(review.transcript_issue, 'the flag goes with a discard too').toBe(true)
  expect(review.note).toBe('Walkthrough: a microphone test, nothing to keep.')
  const detail = await detailOf(request, N.discardWithFlag)
  expect(detail.discarded_at).not.toBeNull()
  expect(detail.assignment, 'a discard assigns no category').toBeNull()
})

test('M3 step 2 the queues now hold only what the next steps need', async ({ request }) => {
  const sum = await summary(request)
  expect(sum.pending, 'High: the five project and article notes; Low: the low article note; New: none').toEqual({
    high: 5,
    low: 1,
    new: 0,
  })
})
