// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from '@playwright/test'
import { getJson, routeProbe, watchApiErrors, type CategoryList, type CategoryVersionList } from './helpers'

// UAT M3 against the live stack. READ-ONLY: these checks open the categories page and one category's history and
// compare them with the API. They never use the create form, an Edit, Deactivate or Activate button, or save anything;
// the user does those in the UAT and the Python live suite checks the result.

const m3 = await routeProbe('/api/categories')

test.describe('categories page against the API', () => {
  test.skip(!m3.available, m3.reason)

  test('the table lists GET /api/categories: name, kind, description, version, origin, active and usage count', async ({
    page,
    request,
  }) => {
    const { items } = await getJson<CategoryList>(request, '/api/categories')
    expect(items.length, 'the API lists categories (at least the seed set)').toBeGreaterThan(0)

    const problems = watchApiErrors(page)
    await page.goto('/categories')
    const rows = page.getByRole('table', { name: 'Categories' }).getByTestId('category-row')
    await expect(rows).toHaveCount(items.length)
    for (const [i, c] of items.entries()) {
      const cells = rows.nth(i).locator('td')
      await expect(cells.nth(0), `row ${i} name`).toHaveText(c.name)
      await expect(cells.nth(1), `${c.name} kind`).toHaveText(c.kind)
      await expect(cells.nth(2), `${c.name} description`).toHaveText(c.description)
      await expect(cells.nth(3), `${c.name} version`).toHaveText(String(c.version))
      await expect(cells.nth(4), `${c.name} origin`).toHaveText(c.origin)
      await expect(cells.nth(5), `${c.name} active`).toHaveText(c.active ? 'yes' : 'no')
      await expect(cells.nth(6), `${c.name} usage count`).toHaveText(String(c.usage_count))
    }
    expect(problems, 'uncaught page errors and failed API calls while the page was open').toEqual([])
  })

  test('opening a category history lists as many versions as GET /api/categories/{id}/versions', async ({
    page,
    request,
  }) => {
    const { items } = await getJson<CategoryList>(request, '/api/categories')
    expect(items.length, 'the API lists categories (at least the seed set)').toBeGreaterThan(0)
    const found = await Promise.all(
      items.map(async (category) => ({
        category,
        versions: (await getJson<CategoryVersionList>(request, `/api/categories/${category.id}/versions`)).items,
      })),
    )
    // The category with the most versions is the most telling one to open (after UAT edits it has several).
    const { category, versions } = found.reduce((best, next) => (next.versions.length > best.versions.length ? next : best))
    expect(versions.length, `${category.name} has a history`).toBeGreaterThan(0)

    const problems = watchApiErrors(page)
    await page.goto('/categories')
    await page.getByRole('button', { name: `History of ${category.name}`, exact: true }).click()
    const drawer = page.getByRole('complementary', { name: `History of ${category.name}` })
    const rows = drawer.getByTestId('version-row')
    await expect(rows).toHaveCount(versions.length)
    // The drawer lists the newest version first, with who edited it and the change note.
    const newestFirst = [...versions].sort((a, b) => b.version - a.version)
    for (const [i, v] of newestFirst.entries()) {
      const cells = rows.nth(i).locator('td')
      await expect(cells.nth(1), `${category.name} row ${i} version`).toHaveText(String(v.version))
      await expect(cells.nth(3), `${category.name} v${v.version} edited by`).toHaveText(v.edited_by)
      await expect(cells.nth(4), `${category.name} v${v.version} change note`).toHaveText(v.change_note ?? '–')
    }
    expect(problems, 'uncaught page errors and failed API calls while the page was open').toEqual([])
  })
})
