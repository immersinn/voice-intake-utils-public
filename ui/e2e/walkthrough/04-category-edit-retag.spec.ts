// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from '@playwright/test'
import { getJson, watchApiErrors, type CategoryList, type CategoryVersionList } from '../helpers'
import {
  N,
  article,
  decision,
  detailOf,
  itemFor,
  openQueue,
  queue,
  rows,
  selectItem,
  summary,
  tab,
  until,
} from './support'

// UAT M3 step 3: edit a category that has pending suggestions, see them flagged, re-tag one (the old suggestion is
// superseded), re-tag the rest of a queue, and compare the two versions in the history drawer.

test.describe.configure({ mode: 'serial' })

const NEW_DESCRIPTION =
  'Ideas, outlines or drafts for a written piece (blog post or article), including guides and explainers.'

test('M3 step 3 category edit: saving Article gives version 2 and flags its pending suggestions', async ({
  page,
  request,
}) => {
  const problems = watchApiErrors(page)
  const pendingArticle = (
    await Promise.all((['high', 'low', 'new'] as const).map(async (b) => (await queue(request, b)).items))
  )
    .flat()
    .filter((i) => i.best_category_name === 'Article')
  expect(pendingArticle.map((i) => i.original_name).sort(), 'three notes wait with Article suggested').toEqual(
    [N.articleHigh1, N.articleHigh2, N.articleLow].sort(),
  )

  await page.goto('/categories')
  const row = page.getByTestId('category-row').filter({ hasText: 'Article' }).first()
  await expect(row.locator('td').nth(3)).toHaveText('1')
  await page.getByRole('button', { name: 'Edit Article' }).click()
  const form = page.getByRole('form', { name: 'Edit Article' })
  await expect(form).toContainText('Saving a change creates version 2.')
  await form.getByLabel('Description').fill(NEW_DESCRIPTION)
  await form.getByLabel('Change note (optional)').fill('Walkthrough: widened to guides')
  await form.getByRole('button', { name: 'Save' }).click()

  await expect(page.getByText('Saved "Article" as version 2.')).toBeVisible()
  await expect(page.getByText('3 pending suggestions flagged.')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Open the review queue' })).toBeVisible()
  await expect(row.locator('td').nth(3), 'the table shows version 2').toHaveText('2')
  await expect(row.locator('td').nth(2)).toHaveText(NEW_DESCRIPTION)
  const list = await getJson<CategoryList>(request, '/api/categories')
  const article_ = list.items.find((c) => c.name === 'Article')
  expect(article_?.version).toBe(2)
  expect(article_?.flagged_count, 'the API counts three flagged suggestions').toBe(3)
  expect(problems, 'page errors and failed API calls').toEqual([])
})

test('M3 step 3 the review queues show the flagged items with the edited flag and a Re-tag button', async ({
  page,
  request,
}) => {
  const sum = await summary(request)
  expect(sum.flagged, 'two High and one Low item are flagged').toEqual({ high: 2, low: 1, new: 0 })
  await openQueue(page, 'high')
  await expect(tab(page, 'high')).toContainText('2 flagged')
  await expect(tab(page, 'low')).toContainText('1 flagged')
  await expect(rows(page).filter({ hasText: 'edited' })).toHaveCount(2)
  await selectItem(page, request, 'high', N.articleHigh1)
  await expect(article(page).getByRole('list', { name: 'Flags' })).toContainText(
    'category edited since this suggestion (v1 to v2)',
  )
  await expect(article(page).getByRole('button', { name: 'Re-tag', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Re-tag all flagged' })).toBeVisible()
  // A flagged item can still be decided: Accept stays available.
  await expect(decision(page).getByRole('button', { name: 'Accept', exact: true })).toBeEnabled()
})

test('M3 step 3 Re-tag: the new suggestion replaces the old one, which is superseded', async ({ page, request }) => {
  const oldItem = await itemFor(request, 'high', N.articleHigh1)
  expect(oldItem?.category_edited).toBe(true)
  await openQueue(page, 'high')
  await selectItem(page, request, 'high', N.articleHigh1)
  await article(page).getByRole('button', { name: 'Re-tag', exact: true }).click()
  await expect(page.getByText('Re-tag queued.')).toBeVisible()

  // The worker re-tags asynchronously: wait for the new pending suggestion, not for a fixed time.
  await until(
    'a new pending suggestion at Article v2 exists',
    async () => (await detailOf(request, N.articleHigh1)).suggestions,
    (s) => s.some((x) => x.status === 'pending' && x.best_category_version === 2),
  )
  const suggestions = (await detailOf(request, N.articleHigh1)).suggestions
  const old = suggestions.find((s) => s.id === oldItem?.id)
  expect(old?.status, 'the old suggestion is superseded').toBe('superseded')
  expect(suggestions.filter((s) => s.status === 'pending'), 'exactly one is pending').toHaveLength(1)
  const fresh = await itemFor(request, 'high', N.articleHigh1)
  expect(fresh?.id).not.toBe(oldItem?.id)
  expect(fresh?.category_edited, 'the new suggestion is not flagged').toBe(false)
  expect(fresh?.best_category_version).toBe(2)
  // On the page the badge and the flag go away once it is stored. Reload rather than wait for the queue's next poll:
  // until then the list still holds the old suggestion, and selecting it shows its stale detail.
  await openQueue(page, 'high')
  await selectItem(page, request, 'high', N.articleHigh1)
  await expect(article(page).getByText('category edited since this suggestion')).toHaveCount(0)
  await expect(article(page).getByRole('button', { name: 'Re-tag', exact: true })).toHaveCount(0)
  await expect(article(page).getByText('Suggested category').locator('xpath=following-sibling::dd[1]')).toContainText(
    'Article (v2)',
  )
  await expect(tab(page, 'high')).toContainText('1 flagged')
})

test('M3 step 3 Re-tag all flagged in the Low queue', async ({ page, request }) => {
  const before = await itemFor(request, 'low', N.articleLow)
  expect(before?.category_edited).toBe(true)
  await openQueue(page, 'low')
  await page.getByRole('button', { name: 'Re-tag all flagged' }).click()
  await expect(page.getByText('Queued 1 re-tag job for the low queue.')).toBeVisible()
  await until(
    'the Low item was re-tagged at Article v2',
    async () => await itemFor(request, 'low', N.articleLow),
    (i) => i !== undefined && i.id !== before?.id && !i.category_edited && i.best_category_version === 2,
  )
  expect((await summary(request)).flagged, 'only the second High note is still flagged').toEqual({
    high: 1,
    low: 0,
    new: 0,
  })
  const old = (await detailOf(request, N.articleLow)).suggestions.find((s) => s.id === before?.id)
  expect(old?.status).toBe('superseded')
})

test('M3 step 3 history drawer: both versions are listed and comparing them highlights the description', async ({
  page,
  request,
}) => {
  const list = await getJson<CategoryList>(request, '/api/categories')
  const cat = list.items.find((c) => c.name === 'Article')
  const versions = (await getJson<CategoryVersionList>(request, `/api/categories/${cat?.id}/versions`)).items
  expect(versions.map((v) => v.version).sort()).toEqual([1, 2])

  await page.goto('/categories')
  await page.getByRole('button', { name: 'History of Article' }).click()
  const drawer = page.getByRole('complementary', { name: 'History of Article' })
  const versionRows = drawer.getByTestId('version-row')
  await expect(versionRows).toHaveCount(2)
  await expect(versionRows.nth(0)).toContainText('Walkthrough: widened to guides')
  const newest = versions.find((v) => v.version === 2)
  const oldest = versions.find((v) => v.version === 1)
  await expect(versionRows.nth(0)).toContainText(newest?.edited_by ?? '?')
  await expect(versionRows.nth(1)).toContainText(oldest?.edited_by ?? '?')
  expect(oldest?.edited_by, 'version 1 is the seed').toBe('seed')
  const comparison = drawer.getByRole('table', { name: 'Comparison of versions 1 and 2' })
  await expect(comparison.locator('[data-field="description"]')).toHaveAttribute('data-changed', 'true')
  await expect(comparison.locator('[data-field="name"]')).toHaveAttribute('data-changed', 'false')
  await expect(comparison.locator('[data-field="kind"]')).toHaveAttribute('data-changed', 'false')
  await expect(comparison.locator('[data-field="active"]')).toHaveAttribute('data-changed', 'false')
  await expect(comparison.locator('[data-field="description"]')).toContainText(NEW_DESCRIPTION)
  await expect(comparison.locator('[data-field="description"]')).toContainText(oldest?.description ?? '?')
  // Unticking one version leaves nothing to compare.
  await drawer.getByLabel('Select version 1').uncheck()
  await expect(drawer.getByText('Select two versions to compare.')).toBeVisible()
  await drawer.getByLabel('Select version 1').check()
  await expect(comparison).toBeVisible()
  await drawer.getByRole('button', { name: 'Close' }).click()
  await expect(drawer).toHaveCount(0)
})
