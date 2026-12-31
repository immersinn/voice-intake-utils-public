// SPDX-License-Identifier: AGPL-3.0-or-later
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import {
  Outlet,
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  ARTICLE_ID,
  JOURNAL_ID,
  PROJECT_ID,
  categoryRows,
  category,
  editResult,
  journalVersions,
  versionRow,
} from '../test/categoryFixtures'
import { holdRequests, mockFetch } from '../test/mockFetch'
import type { MockReply } from '../test/mockFetch'
import { CategoriesPage } from './CategoriesPage'

afterEach(() => vi.unstubAllGlobals())

const NEW_ID = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'
const staleBody = {
  code: 'stale_version',
  message: 'category is at version 3, not 2; reload and retry',
  field: 'expected_version',
}

/** The page under its own small router: `/categories` for the page, `/review` for the link the flagged notice has. */
function renderPage() {
  const root = createRootRoute({ component: Outlet })
  const routeTree = root.addChildren([
    createRoute({ getParentRoute: () => root, path: '/categories', component: CategoriesPage }),
    createRoute({ getParentRoute: () => root, path: '/review', component: () => <p>Review queue</p> }),
  ])
  const router = createRouter({
    routeTree,
    history: createMemoryHistory({ initialEntries: ['/categories'] }),
  })
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
  return { ...view, queryClient }
}

function setup(extra: Record<string, MockReply | ((req: { body: unknown }) => MockReply)> = {}, rows = categoryRows()) {
  return mockFetch({
    'GET /api/categories': { body: { items: rows } },
    [`GET /api/categories/${JOURNAL_ID}/versions`]: { body: { items: journalVersions() } },
    ...extra,
  })
}

const row = (name: string) =>
  screen.getAllByTestId('category-row').find((r) => within(r).queryByText(name, { selector: 'td' }))!
const cells = (r: HTMLElement) => within(r).getAllByRole('cell').map((c) => c.textContent)
const patchCalls = (m: ReturnType<typeof mockFetch>) => m.calls.filter((c) => c.method === 'PATCH')
const dates = (iso: string) => new Date(iso).toLocaleString()

describe('CategoriesPage table', () => {
  it('shows name, kind, description, version, origin, active and usage count of every category', async () => {
    setup()
    renderPage()
    expect(await screen.findByRole('heading', { name: 'Categories' })).toBeInTheDocument()
    await screen.findAllByTestId('category-row')
    expect(screen.getAllByRole('columnheader').map((h) => h.textContent)).toEqual([
      'Name', 'Kind', 'Description', 'Version', 'Origin', 'Active', 'Usage', 'Actions',
    ])
    const rows = screen.getAllByTestId('category-row')
    expect(rows).toHaveLength(3)
    expect(cells(row('Journal')).slice(0, 7)).toEqual([
      'Journal', 'journal', 'Personal reflections and daily notes', '2', 'seed', 'yes', '4',
    ])
    expect(cells(row('Article')).slice(0, 7)).toEqual([
      'Article', 'article', 'Ideas for long-form writing', '1', 'seed', 'yes', '0',
    ])
    expect(cells(row('VoiceIntake')).slice(0, 7)).toEqual([
      'VoiceIntake', 'project', 'Notes about this project', '3', 'human', 'no', '2',
    ])
    expect(within(row('Journal')).getByRole('button', { name: 'Deactivate Journal' })).toBeInTheDocument()
    expect(within(row('VoiceIntake')).getByRole('button', { name: 'Activate VoiceIntake' })).toBeInTheDocument()
  })

  it('shows a loading state, an empty state and a load error', async () => {
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})))
    const loading = renderPage()
    expect(await screen.findByText('Loading…')).toBeInTheDocument()
    loading.unmount()
    mockFetch({ 'GET /api/categories': { body: { items: [] } } })
    const empty = renderPage()
    expect(await screen.findByText('No categories yet.')).toBeInTheDocument()
    empty.unmount()
    mockFetch({ 'GET /api/categories': { status: 500, body: { code: 'db_error', message: 'down', field: null } } })
    renderPage()
    expect(await screen.findByRole('alert')).toHaveTextContent('db_error: down')
  })
})

describe('CategoriesPage create', () => {
  const created = category({ id: NEW_ID, name: 'Recipes', kind: 'article', origin: 'human', version: 1, usage_count: 0 })

  async function fill(form: HTMLElement, name: string, description = 'Cooking notes') {
    await userEvent.type(within(form).getByLabelText('Name'), name)
    await userEvent.selectOptions(within(form).getByLabelText('Kind'), 'article')
    await userEvent.type(within(form).getByLabelText('Description'), description)
    await userEvent.click(within(form).getByRole('button', { name: 'Create' }))
  }

  it('posts name, kind and description without an origin, then reloads and clears the form', async () => {
    const m = setup({ 'POST /api/categories': { status: 201, body: created } })
    renderPage()
    const form = await screen.findByRole('form', { name: 'Create category' })
    await fill(form, '  Recipes ')
    expect(await screen.findByText('Created "Recipes" at version 1.')).toBeInTheDocument()
    expect(m.calls.filter((c) => c.method === 'POST').map((c) => c.body)).toEqual([
      { name: 'Recipes', kind: 'article', description: 'Cooking notes' },
    ])
    expect(m.count('GET', '/api/categories')).toBeGreaterThan(1)
    expect(within(form).getByLabelText('Name')).toHaveValue('')
    expect(within(form).getByLabelText('Kind')).toHaveValue('journal')
    expect(within(form).getByLabelText('Description')).toHaveValue('')
  })

  it.each([
    ['reserved_name', "'other' is a reserved name; pick a specific one"],
    ['duplicate_name', "a category named 'other' already exists"],
  ])('shows a %s 422 on the name field and keeps what was typed', async (code, message) => {
    setup({ 'POST /api/categories': { status: 422, body: { code, message, field: 'name' } } })
    renderPage()
    const form = await screen.findByRole('form', { name: 'Create category' })
    await fill(form, 'other')
    const alert = await within(form).findByRole('alert')
    expect(alert).toHaveTextContent(message)
    const name = within(form).getByLabelText('Name')
    expect(name).toHaveAttribute('aria-invalid', 'true')
    expect(name).toHaveAccessibleDescription(message)
    expect(name).toHaveValue('other')
    expect(within(form).getByLabelText('Description')).not.toHaveAttribute('aria-invalid')
    // an inline message, not a page banner
    expect(screen.getAllByRole('alert')).toHaveLength(1)
    expect(screen.queryByText(/^Created/)).toBeNull()
  })

  it('shows a 422 about another field next to that field and clears it on the next save', async () => {
    let fail = true
    setup({
      'POST /api/categories': () =>
        fail
          ? { status: 422, body: { code: 'validation_error', message: 'description must not be empty', field: 'description' } }
          : { status: 201, body: created },
    })
    renderPage()
    const form = await screen.findByRole('form', { name: 'Create category' })
    await userEvent.type(within(form).getByLabelText('Name'), 'Recipes')
    await userEvent.click(within(form).getByRole('button', { name: 'Create' }))
    expect(await within(form).findByRole('alert')).toHaveTextContent('description must not be empty')
    expect(within(form).getByLabelText('Description')).toHaveAttribute('aria-invalid', 'true')
    expect(within(form).getByLabelText('Name')).not.toHaveAttribute('aria-invalid')
    fail = false
    await userEvent.type(within(form).getByLabelText('Description'), 'Cooking notes')
    await userEvent.click(within(form).getByRole('button', { name: 'Create' }))
    expect(await screen.findByText('Created "Recipes" at version 1.')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('falls back to the HTTP status when an error has no body', async () => {
    setup({ 'POST /api/categories': { status: 502 } })
    renderPage()
    const form = await screen.findByRole('form', { name: 'Create category' })
    await fill(form, 'Recipes')
    expect(await within(form).findByRole('alert')).toHaveTextContent('http_error: HTTP 502')
  })

  it('shows an error that names no field as a banner in the form', async () => {
    setup({ 'POST /api/categories': { status: 500, body: { code: 'db_error', message: 'down', field: null } } })
    renderPage()
    const form = await screen.findByRole('form', { name: 'Create category' })
    await fill(form, 'Recipes')
    expect(await within(form).findByRole('alert')).toHaveTextContent('db_error: down')
    expect(within(form).getByLabelText('Name')).not.toHaveAttribute('aria-invalid')
  })
})

describe('CategoriesPage edit', () => {
  const openEdit = async (name = 'Journal') => {
    await userEvent.click(await screen.findByRole('button', { name: `Edit ${name}` }))
    return screen.findByRole('form', { name: `Edit ${name}` })
  }

  it('starts from the current values and cancels without a request', async () => {
    const m = setup()
    renderPage()
    const form = await openEdit()
    expect(within(form).getByLabelText('Name')).toHaveValue('Journal')
    expect(within(form).getByLabelText('Kind')).toHaveValue('journal')
    expect(within(form).getByLabelText('Description')).toHaveValue('Personal reflections and daily notes')
    expect(within(form).getByLabelText('Change note (optional)')).toHaveValue('')
    expect(form).toHaveTextContent('Saving a change creates version 3.')
    await userEvent.click(within(form).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByRole('form', { name: 'Edit Journal' })).toBeNull()
    expect(patchCalls(m)).toHaveLength(0)
    expect(screen.getByRole('button', { name: 'Edit Journal' })).toBeInTheDocument()
  })

  it('sends expected_version, the changed fields and the change note, then reports the new version', async () => {
    const m = setup({
      [`PATCH /api/categories/${JOURNAL_ID}`]: {
        body: editResult({ category: category({ version: 3, name: 'Diary', kind: 'project' }) }),
      },
    })
    renderPage()
    const form = await openEdit()
    const name = within(form).getByLabelText('Name')
    await userEvent.clear(name)
    await userEvent.type(name, ' Diary ')
    await userEvent.selectOptions(within(form).getByLabelText('Kind'), 'project')
    await userEvent.type(within(form).getByLabelText('Change note (optional)'), ' better name ')
    await userEvent.click(within(form).getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('Saved "Diary" as version 3.')).toBeInTheDocument()
    expect(patchCalls(m).map((c) => c.body)).toEqual([
      { expected_version: 2, name: 'Diary', kind: 'project', change_note: 'better name' },
    ])
    expect(screen.queryByRole('form', { name: 'Edit Journal' })).toBeNull()
    expect(m.count('GET', '/api/categories')).toBeGreaterThan(1)
    expect(screen.queryByText(/flagged/)).toBeNull()
  })

  it('keeps the other rows from opening an editor while a save is pending, and shows the save result', async () => {
    setup({ [`PATCH /api/categories/${JOURNAL_ID}`]: { body: editResult() } })
    renderPage()
    const hold = holdRequests((r) => r.method === 'PATCH')
    const form = await openEdit()
    await userEvent.type(within(form).getByLabelText('Description'), ' more')
    await userEvent.click(within(form).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(hold.started).toBe(1))
    expect(screen.getByRole('button', { name: 'Edit Article' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Edit VoiceIntake' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Edit Article' }))
    expect(screen.queryByRole('form', { name: 'Edit Article' })).toBeNull()

    hold.release()
    expect(await screen.findByText(/Saved "Journal" as version 3\./)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Edit Article' })).toBeEnabled()
  })

  it('sends only the description when only that changed', async () => {
    const m = setup({ [`PATCH /api/categories/${ARTICLE_ID}`]: { body: editResult() } })
    renderPage()
    const form = await openEdit('Article')
    const description = within(form).getByLabelText('Description')
    await userEvent.clear(description)
    await userEvent.type(description, 'Ideas for essays')
    await userEvent.click(within(form).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(patchCalls(m)).toHaveLength(1))
    expect(patchCalls(m)[0].body).toEqual({ expected_version: 1, description: 'Ideas for essays' })
  })

  it('shows how many pending suggestions the edit flagged, with a link to the review queue', async () => {
    setup({ [`PATCH /api/categories/${JOURNAL_ID}`]: { body: editResult({ flagged: 2 }) } })
    renderPage()
    const form = await openEdit()
    await userEvent.type(within(form).getByLabelText('Description'), ' and more')
    await userEvent.click(within(form).getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/2 pending suggestions flagged/)).toBeInTheDocument()
    const link = screen.getByRole('link', { name: 'Open the review queue' })
    expect(link).toHaveAttribute('href', '/review')
    await userEvent.click(link)
    expect(await screen.findByText('Review queue')).toBeInTheDocument()
  })

  it('says "suggestion" for exactly one flagged', async () => {
    setup({ [`PATCH /api/categories/${JOURNAL_ID}`]: { body: editResult({ flagged: 1 }) } })
    renderPage()
    const form = await openEdit()
    await userEvent.type(within(form).getByLabelText('Description'), '!')
    await userEvent.click(within(form).getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/1 pending suggestion flagged\./)).toBeInTheDocument()
  })

  it('reports a save that changed nothing, without the flagged notice', async () => {
    const m = setup({
      [`PATCH /api/categories/${JOURNAL_ID}`]: { body: editResult({ category: category(), changed: false, flagged: 3 }) },
    })
    renderPage()
    const form = await openEdit()
    await userEvent.click(within(form).getByRole('button', { name: 'Save' }))
    expect(await screen.findByText('No changes to "Journal"; it stays at version 2.')).toBeInTheDocument()
    expect(patchCalls(m)[0].body).toEqual({ expected_version: 2 })
    expect(screen.queryByText(/flagged/)).toBeNull()
  })

  it('shows a reserved-name 422 on the name field and keeps the form open', async () => {
    setup({
      [`PATCH /api/categories/${JOURNAL_ID}`]: {
        status: 422,
        body: { code: 'reserved_name', message: "'misc' is a reserved name; pick a specific one", field: 'name' },
      },
    })
    renderPage()
    const form = await openEdit()
    const name = within(form).getByLabelText('Name')
    await userEvent.clear(name)
    await userEvent.type(name, 'Misc')
    await userEvent.click(within(form).getByRole('button', { name: 'Save' }))
    expect(await within(form).findByRole('alert')).toHaveTextContent("'misc' is a reserved name; pick a specific one")
    expect(name).toHaveAttribute('aria-invalid', 'true')
    expect(name).toHaveValue('Misc')
    expect(screen.getByRole('form', { name: 'Edit Journal' })).toBeInTheDocument()
  })

  it('on a 409 reloads the category, restarts the form from it and says it changed elsewhere', async () => {
    let rows = categoryRows()
    const m = mockFetch({
      'GET /api/categories': () => ({ body: { items: rows } }),
      [`PATCH /api/categories/${JOURNAL_ID}`]: () => {
        rows = [category({ version: 3, description: 'Rewritten in another tab' }), ...rows.slice(1)]
        return { status: 409, body: staleBody }
      },
    })
    renderPage()
    const form = await openEdit()
    await userEvent.type(within(form).getByLabelText('Description'), ' (my edit)')
    await userEvent.click(within(form).getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/"Journal" was changed elsewhere/)).toBeInTheDocument()
    expect(patchCalls(m)[0].body).toEqual({ expected_version: 2, description: 'Personal reflections and daily notes (my edit)' })
    expect(m.count('GET', '/api/categories')).toBe(2)
    // still editing, now from version 3 and its text, with the conflict shown only as the notice
    const again = await screen.findByRole('form', { name: 'Edit Journal' })
    await waitFor(() => expect(within(again).getByLabelText('Description')).toHaveValue('Rewritten in another tab'))
    expect(again).toHaveTextContent('(version 3)')
    expect(again).toHaveTextContent('Saving a change creates version 4.')
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('refreshes the categories, their history, the review queues and the stats after a save', async () => {
    setup({ [`PATCH /api/categories/${JOURNAL_ID}`]: { body: editResult() } })
    const { queryClient } = renderPage()
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    const form = await openEdit()
    await userEvent.click(within(form).getByRole('button', { name: 'Save' }))
    await screen.findByText(/^Saved/)
    expect(invalidate.mock.calls.map(([filters]) => filters?.queryKey)).toEqual(
      expect.arrayContaining([['categories'], ['category-versions'], ['review'], ['stats']]),
    )
  })
})

describe('CategoriesPage activate and deactivate', () => {
  it('deactivates and reactivates under the version shown', async () => {
    const m = setup({
      [`PATCH /api/categories/${JOURNAL_ID}`]: { body: editResult({ category: category({ active: false, version: 3 }), flagged: 1 }) },
      [`PATCH /api/categories/${PROJECT_ID}`]: {
        body: editResult({ category: category({ id: PROJECT_ID, name: 'VoiceIntake', version: 4 }) }),
      },
    })
    renderPage()
    await screen.findAllByTestId('category-row')
    await userEvent.click(within(row('Journal')).getByRole('button', { name: 'Deactivate Journal' }))
    expect(await screen.findByText('Saved "Journal" as version 3.')).toBeInTheDocument()
    expect(screen.getByText(/1 pending suggestion flagged/)).toBeInTheDocument()
    await userEvent.click(within(row('VoiceIntake')).getByRole('button', { name: 'Activate VoiceIntake' }))
    await waitFor(() => expect(patchCalls(m)).toHaveLength(2))
    expect(patchCalls(m).map((c) => c.body)).toEqual([
      { expected_version: 2, active: false },
      { expected_version: 3, active: true },
    ])
    expect(await screen.findByText('Saved "VoiceIntake" as version 4.')).toBeInTheDocument()
  })

  it('on a 409 shows the changed-elsewhere notice and reloads', async () => {
    const m = setup({ [`PATCH /api/categories/${JOURNAL_ID}`]: { status: 409, body: staleBody } })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Deactivate Journal' }))
    expect(await screen.findByText(/"Journal" was changed elsewhere/)).toBeInTheDocument()
    expect(m.count('GET', '/api/categories')).toBe(2)
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('shows any other failure as a banner', async () => {
    setup({ [`PATCH /api/categories/${JOURNAL_ID}`]: { status: 500, body: { code: 'db_error', message: 'down', field: null } } })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Deactivate Journal' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('db_error: down')
  })
})

describe('CategoriesPage history', () => {
  const FIELDS = ['name', 'kind', 'description', 'active']
  const fieldRows = (scope: HTMLElement) => Array.from(scope.querySelectorAll('[data-field]'))
  const changed = (scope: HTMLElement) =>
    fieldRows(scope)
      .filter((r) => r.getAttribute('data-changed') === 'true')
      .map((r) => r.getAttribute('data-field'))

  async function openHistory() {
    await userEvent.click(await screen.findByRole('button', { name: 'History of Journal' }))
    const drawer = await screen.findByRole('complementary', { name: 'History of Journal' })
    await within(drawer).findAllByTestId('version-row')
    return drawer
  }

  it('lists every version with edited_at, edited_by and the change note, newest first', async () => {
    setup()
    renderPage()
    const drawer = await openHistory()
    const rows = within(drawer).getAllByTestId('version-row')
    expect(rows.map((r) => cells(r)[1])).toEqual(['4', '3', '2', '1'])
    expect(cells(rows[2])).toEqual(['', '2', dates('2026-03-02T10:00:00'), 'immersinn', 'broader description'])
    expect(cells(rows[3])).toEqual(['', '1', dates('2026-03-01T10:00:00'), 'seed', '–'])
    expect(cells(rows[0])[4]).toBe('renamed')
  })

  it('compares the two newest versions at first and highlights exactly the fields that differ', async () => {
    setup()
    renderPage()
    const drawer = await openHistory()
    const table = within(drawer).getByRole('table', { name: 'Comparison of versions 3 and 4' })
    expect(fieldRows(table).map((r) => r.getAttribute('data-field'))).toEqual(FIELDS)
    expect(changed(table)).toEqual(['name', 'kind'])
    expect(within(table).getAllByText('changed')).toHaveLength(2)
    // side by side: the older version first, the newer second
    expect(cells(fieldRows(table)[0] as HTMLElement)).toEqual(['Journal', 'Diary', 'changed'])
    expect(cells(fieldRows(table)[1] as HTMLElement)).toEqual(['journal', 'project', 'changed'])
    expect(cells(fieldRows(table)[3] as HTMLElement)).toEqual(['inactive', 'inactive', ''])
    expect(within(table).getByRole('columnheader', { name: 'Version 3' })).toBeInTheDocument()
    expect(within(table).getByRole('columnheader', { name: 'Version 4' })).toBeInTheDocument()
  })

  it('compares any two selected versions and keeps two selected at most', async () => {
    setup()
    renderPage()
    const drawer = await openHistory()
    const box = (n: number) => within(drawer).getByRole('checkbox', { name: `Select version ${n}` })
    expect(box(3)).toBeChecked()
    expect(box(4)).toBeChecked()

    await userEvent.click(box(4))
    expect(within(drawer).getByText('Select two versions to compare.')).toBeInTheDocument()
    expect(within(drawer).queryByRole('table', { name: /Comparison/ })).toBeNull()

    await userEvent.click(box(1))
    const v1v3 = within(drawer).getByRole('table', { name: 'Comparison of versions 1 and 3' })
    expect(changed(v1v3)).toEqual(['description', 'active'])
    expect(cells(fieldRows(v1v3)[2] as HTMLElement)).toEqual([
      'Personal reflections', 'Personal reflections and daily notes', 'changed',
    ])
    expect(cells(fieldRows(v1v3)[3] as HTMLElement)).toEqual(['active', 'inactive', 'changed'])
    expect(fieldRows(v1v3).filter((r) => r.getAttribute('data-changed') === 'false')).toHaveLength(2)

    await userEvent.click(box(3))
    await userEvent.click(box(2))
    const v1v2 = within(drawer).getByRole('table', { name: 'Comparison of versions 1 and 2' })
    expect(changed(v1v2)).toEqual(['description'])

    // a third pick drops the earliest pick (version 1), leaving 2 and 4
    await userEvent.click(box(4))
    expect(box(1)).not.toBeChecked()
    expect(changed(within(drawer).getByRole('table', { name: 'Comparison of versions 2 and 4' }))).toEqual([
      'name', 'kind', 'active',
    ])
  })

  it('resets the comparison to the newest two versions when the drawer switches to another category', async () => {
    const articleVersions = [
      versionRow({ category_id: ARTICLE_ID, name: 'Article', kind: 'article', description: 'Long-form ideas' }),
      versionRow({ category_id: ARTICLE_ID, version: 2, name: 'Article', kind: 'article', description: 'Ideas for writing' }),
    ]
    setup({ [`GET /api/categories/${ARTICLE_ID}/versions`]: { body: { items: articleVersions } } })
    renderPage()
    const journal = await openHistory()
    const box = (n: number) => within(journal).getByRole('checkbox', { name: `Select version ${n}` })
    await userEvent.click(box(4))
    await userEvent.click(box(1))
    expect(within(journal).getByRole('table', { name: 'Comparison of versions 1 and 3' })).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'History of Article' }))
    const article = await screen.findByRole('complementary', { name: 'History of Article' })
    await within(article).findAllByTestId('version-row')
    expect(within(article).getByRole('table', { name: 'Comparison of versions 1 and 2' })).toBeInTheDocument()
    expect(within(article).getByRole('checkbox', { name: 'Select version 1' })).toBeChecked()
    expect(within(article).getByRole('checkbox', { name: 'Select version 2' })).toBeChecked()
  })

  it('has nothing to compare for a category with one version, and closes', async () => {
    setup({ [`GET /api/categories/${JOURNAL_ID}/versions`]: { body: { items: [versionRow()] } } })
    renderPage()
    const drawer = await openHistory()
    expect(within(drawer).getByText('Only one version, nothing to compare.')).toBeInTheDocument()
    await userEvent.click(within(drawer).getByRole('button', { name: 'Close' }))
    expect(screen.queryByRole('complementary', { name: 'History of Journal' })).toBeNull()
  })

  it('shows a history load error', async () => {
    setup({
      [`GET /api/categories/${JOURNAL_ID}/versions`]: { status: 404, body: { code: 'not_found', message: 'gone', field: null } },
    })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'History of Journal' }))
    const drawer = await screen.findByRole('complementary', { name: 'History of Journal' })
    expect(await within(drawer).findByRole('alert')).toHaveTextContent('not_found: gone')
  })

  it('reloads the open history after an edit', async () => {
    const m = setup({ [`PATCH /api/categories/${ARTICLE_ID}`]: { body: editResult() } })
    renderPage()
    await openHistory()
    const before = m.count('GET', `/api/categories/${JOURNAL_ID}/versions`)
    await userEvent.click(screen.getByRole('button', { name: 'Edit Article' }))
    await userEvent.click(within(await screen.findByRole('form', { name: 'Edit Article' })).getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(m.count('GET', `/api/categories/${JOURNAL_ID}/versions`)).toBeGreaterThan(before))
  })
})
