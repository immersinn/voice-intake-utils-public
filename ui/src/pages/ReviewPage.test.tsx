// SPDX-License-Identifier: AGPL-3.0-or-later
import {
  Outlet,
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { Bucket, DecisionInput, ReviewItemRow, ReviewQueueSummary } from '../api/review'
import { isTypingTarget } from '../components/review/useReviewShortcuts'
import { formatDate } from '../components/format'
import { stats } from '../test/fixtures'
import { holdRequests, mockFetch } from '../test/mockFetch'
import type { MockHandler, MockReply } from '../test/mockFetch'
import {
  CAT_ARTICLE,
  REC1,
  SUG1,
  SUG2,
  SUG3,
  TRN1,
  TRN3,
  REC3,
  bulkResult,
  categories,
  decisionResponse,
  itemList,
  newRow,
  reviewDetail,
  reviewRow,
  reviewRow2,
  reviewSummary,
} from '../test/reviewFixtures'
import { ReviewPage } from './ReviewPage'

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
  window.localStorage.clear()
})

/** `/review` is wired by the router; the page is rendered here under its own two-route tree. */
function renderReview() {
  const root = createRootRoute({ component: Outlet })
  const review = createRoute({ getParentRoute: () => root, path: '/review', component: ReviewPage })
  const recording = createRoute({
    getParentRoute: () => root,
    path: '/recordings/$id',
    component: () => <p>recording page</p>,
  })
  const router = createRouter({
    routeTree: root.addChildren([review, recording]),
    history: createMemoryHistory({ initialEntries: ['/review'] }),
  })
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>,
  )
}

const NEW_ROW = newRow({ id: SUG3, recording_id: REC3, transcript_id: TRN3, original_name: 'REC003.mp3' })

type Options = {
  queues?: Partial<Record<Bucket, ReviewItemRow[]>>
  summary?: ReviewQueueSummary
  /** A reply for a decision; the item leaves the queues unless the status is an error. */
  decision?: (id: string, body: DecisionInput, decided: Set<string>) => MockReply
  extra?: Record<string, MockReply | MockHandler>
}

/** A review API with queues that shrink as decisions land, like the real one. */
function mockReview(opts: Options = {}) {
  const queues = { high: [reviewRow(), reviewRow2()], low: [], new: [NEW_ROW], ...opts.queues }
  const decided = new Set<string>()
  const decision: NonNullable<Options['decision']> = opts.decision ?? (() => ({ body: decisionResponse() }))
  const routes: Record<string, MockReply | MockHandler> = {
    'GET /api/review/summary': () => ({ body: opts.summary ?? reviewSummary() }),
    'GET /api/review/items': ({ url }) => {
      const bucket = url.searchParams.get('bucket') as Bucket
      return { body: itemList(queues[bucket].filter((r) => !decided.has(r.id))) }
    },
    'GET /api/categories': { body: categories() },
    'POST /api/review/retag-flagged': { body: { queued: 2, job_ids: [1, 2] } },
    'POST /api/review/bulk-accept': () => ({ body: bulkResult() }),
  }
  for (const row of Object.values(queues).flat()) {
    routes[`GET /api/review/items/${row.id}`] = () => ({
      body: reviewDetail({
        ...row,
        transcript_url: `/api/transcripts/${row.transcript_id}`,
        audio_url: `/api/recordings/${row.recording_id}/audio`,
      }),
    })
    routes[`POST /api/review/items/${row.id}/decision`] = ({ body }) => {
      const reply = decision(row.id, body as DecisionInput, decided)
      if ((reply.status ?? 200) < 300) decided.add(row.id)
      return reply
    }
    routes[`POST /api/review/items/${row.id}/retag`] = { body: { queued: 1, job_ids: [3] } }
  }
  return mockFetch({ ...routes, ...opts.extra })
}

const posts = (m: ReturnType<typeof mockFetch>, suffix: string) =>
  m.calls.filter((c) => c.method === 'POST' && c.path.endsWith(suffix))

const title = (name: string) => screen.findByRole('heading', { name })
const button = (name: string) => screen.findByRole('button', { name })
const staleReply = { status: 409, body: { code: 'stale_status', message: 'suggestion is reviewed', field: null } }

describe('ReviewPage', () => {
  it('shows tabs with counts and flagged counts', async () => {
    mockReview({ summary: reviewSummary({ flagged: { high: 1, low: 0, new: 0 } }) })
    renderReview()
    expect(await screen.findByRole('tab', { name: 'High 3 1 flagged' })).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('tab', { name: 'Low 2' })).toHaveAttribute('aria-selected', 'false')
    expect(screen.getByRole('tab', { name: 'New 1' })).toBeInTheDocument()
  })

  it('refetches the queue and the counts while jobs are active, so a re-tag shows up without a reload', async () => {
    const m = mockReview({
      extra: {
        'GET /api/config': { body: { UI_POLL_S: 0.05 } },
        'GET /api/stats': { body: stats({ active_jobs: 1 }) },
      },
    })
    renderReview()
    expect(await title('REC001.mp3')).toBeInTheDocument()
    await waitFor(() => expect(m.count('GET', '/api/review/items')).toBeGreaterThanOrEqual(3))
    expect(m.count('GET', '/api/review/summary')).toBeGreaterThanOrEqual(3)
  })

  it('does not poll the queue at the active rate while no job is active', async () => {
    const m = mockReview({
      extra: {
        'GET /api/config': { body: { UI_POLL_S: 0.05 } },
        'GET /api/stats': { body: stats({ active_jobs: 0 }) },
      },
    })
    renderReview()
    expect(await title('REC001.mp3')).toBeInTheDocument()
    await waitFor(() => expect(m.count('GET', '/api/stats')).toBeGreaterThanOrEqual(1))
    await new Promise((resolve) => setTimeout(resolve, 400))
    expect(m.count('GET', '/api/review/items')).toBe(1)
  })

  it('renders every field of an item and both flags', async () => {
    const flagged = reviewRow({
      category_edited: true,
      already_reviewed: true,
      best_category_current_version: 3,
      assignment: { category_id: CAT_ARTICLE, category_name: 'Article', category_version: 1, assigned_at: null },
    })
    mockReview({
      queues: { high: [flagged] },
      summary: reviewSummary({ flagged: { high: 1, low: 0, new: 0 } }),
    })
    const { container } = renderReview()
    const item = within(await screen.findByRole('article', { name: 'Review item' }))
    expect(await title('REC001.mp3')).toBeInTheDocument()
    expect(item.getByText(formatDate('2026-03-04T10:00:00'))).toBeInTheDocument()
    expect(item.getByText('FOLDER_A')).toBeInTheDocument()
    expect(item.getByText('Journal (v2)')).toBeInTheDocument()
    expect(item.getByText('92%')).toBeInTheDocument()
    expect(item.getByText('Article (v1)')).toBeInTheDocument()
    expect(item.getByText('category edited since this suggestion')).toBeInTheDocument()
    expect(item.getByText('(v2 to v3)')).toBeInTheDocument()
    expect(item.getByText('already reviewed as Article')).toBeInTheDocument()
    expect(await item.findByText('Talks about the day and feelings')).toBeInTheDocument()
    expect(item.getByText('Article (35%)')).toBeInTheDocument()
    expect(item.getByText(/cccccccc-cccc-4ccc-8ccc-ccccccccccc3 \(10%\)/)).toBeInTheDocument()
    expect(item.getByText('Today I went to the market and thought about the kitchen.')).toBeInTheDocument()
    expect(item.getByText('1:15')).toBeInTheDocument()
    expect(container.querySelector('audio')).toHaveAttribute('src', `/api/recordings/${REC1}/audio`)
    expect(item.getByRole('link', { name: 'Full transcript' })).toHaveAttribute(
      'href',
      `/api/transcripts/${TRN1}/markdown`,
    )
    expect(item.getByRole('link', { name: 'Recording detail' })).toHaveAttribute('href', `/recordings/${REC1}`)
    expect(item.getByRole('button', { name: 'Re-tag' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Re-tag all flagged' })).toBeInTheDocument()
  })

  it('says so when the transcript excerpt is not available', async () => {
    mockReview({
      extra: { [`GET /api/review/items/${SUG1}`]: { body: reviewDetail({ excerpt: null, alternatives: [] }) } },
    })
    renderReview()
    expect(await screen.findByText('The transcript file is not available.')).toBeInTheDocument()
    expect(screen.getByText('None.')).toBeInTheDocument()
  })

  it('shows an empty queue', async () => {
    mockReview({ queues: { high: [] } })
    renderReview()
    expect(await screen.findByText('Nothing to review in this queue.')).toBeInTheDocument()
    expect(screen.queryByRole('region', { name: 'Decision' })).toBeNull()
    expect(screen.getByRole('button', { name: 'Accept all shown' })).toBeDisabled()
  })

  it('selects items from the list', async () => {
    mockReview()
    renderReview()
    expect(await title('REC001.mp3')).toBeInTheDocument()
    const rows = within(screen.getByRole('list', { name: 'Review items' })).getAllByRole('button')
    expect(rows[0]).toHaveAttribute('aria-current', 'true')
    await userEvent.click(rows[1])
    expect(await title('REC002.mp3')).toBeInTheDocument()
    expect(rows[1]).toHaveAttribute('aria-current', 'true')
  })

  it('pages the queue with the server cursor', async () => {
    const m = mockReview({
      extra: {
        'GET /api/review/items': ({ url }) =>
          url.searchParams.get('cursor') === 'c1'
            ? { body: itemList([reviewRow2()], { total: 2 }) }
            : { body: itemList([reviewRow()], { total: 2, next_cursor: 'c1' }) },
      },
    })
    renderReview()
    expect(await screen.findByText('Showing 1 of 2')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Load more' }))
    expect(await screen.findByText('Showing 2 of 2')).toBeInTheDocument()
    expect(m.calls.filter((c) => c.path === '/api/review/items').map((c) => c.search.get('cursor'))).toEqual([
      null,
      'c1',
    ])
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull()
  })

  describe('decisions', () => {
    it('accept posts the decision and selects the next item', async () => {
      const m = mockReview()
      renderReview()
      await userEvent.click(await button('Accept'))
      expect(await title('REC002.mp3')).toBeInTheDocument()
      expect(posts(m, '/decision')).toHaveLength(1)
      expect(posts(m, '/decision')[0]).toMatchObject({
        path: `/api/review/items/${SUG1}/decision`,
        body: { action: 'accept', expected_status: 'pending', transcript_issue: false, note: null },
      })
      expect(screen.queryByRole('heading', { name: 'REC001.mp3' })).toBeNull()
    })

    it('after the last item, the previous one is selected', async () => {
      mockReview()
      renderReview()
      await title('REC001.mp3')
      await userEvent.click(within(screen.getByRole('list', { name: 'Review items' })).getAllByRole('button')[1])
      await userEvent.click(await button('Accept'))
      expect(await title('REC001.mp3')).toBeInTheDocument()
      expect(screen.queryByRole('heading', { name: 'REC002.mp3' })).toBeNull()
    })

    it('the only item decided leaves an empty queue', async () => {
      mockReview({ queues: { high: [reviewRow()] } })
      renderReview()
      await userEvent.click(await button('Discard'))
      expect(await screen.findByText('Nothing to review in this queue.')).toBeInTheDocument()
    })

    it('change posts the chosen active category', async () => {
      const m = mockReview()
      renderReview()
      const picker = await screen.findByRole('combobox', { name: 'Change to category' })
      expect(within(picker).queryByRole('option', { name: 'Retired' })).toBeNull()
      expect(screen.getByRole('button', { name: 'Change' })).toBeDisabled()
      await userEvent.selectOptions(picker, 'Article')
      await userEvent.click(screen.getByRole('button', { name: 'Change' }))
      await title('REC002.mp3')
      expect(posts(m, '/decision')[0].body).toEqual({
        action: 'change',
        category_id: CAT_ARTICLE,
        expected_status: 'pending',
        transcript_issue: false,
        note: null,
      })
    })

    it('a 409 refetches the queue and shows the notice', async () => {
      const m = mockReview({
        decision: (_id, _body, decided) => {
          decided.add(SUG1) // reviewed in another tab
          return staleReply
        },
      })
      renderReview()
      await userEvent.click(await button('Accept'))
      expect(await screen.findByText(/This item changed since you opened it/)).toBeInTheDocument()
      await waitFor(() => expect(m.count('GET', '/api/review/items')).toBeGreaterThan(1))
      // the stale item is gone and the one that took its place is shown
      expect(await title('REC002.mp3')).toBeInTheDocument()
      expect(screen.queryByRole('heading', { name: 'REC001.mp3' })).toBeNull()
      expect(screen.getByText(/This item changed since you opened it/)).toBeInTheDocument()
    })

    it('a 422 without a field is a banner and keeps the item', async () => {
      mockReview({
        decision: () => ({
          status: 422,
          body: { code: 'category_inactive', message: "category 'Journal' is inactive", field: null },
        }),
      })
      renderReview()
      await userEvent.click(await button('Accept'))
      expect(await screen.findByRole('alert')).toHaveTextContent("category_inactive: category 'Journal' is inactive")
      expect(screen.getByRole('heading', { name: 'REC001.mp3' })).toBeInTheDocument()
    })

    it('a 422 on the note shows next to the note', async () => {
      mockReview({
        decision: () => ({
          status: 422,
          body: { code: 'validation_error', message: 'note is too long', field: 'note' },
        }),
      })
      renderReview()
      await userEvent.click(await button('Discard'))
      expect(await screen.findByRole('textbox', { name: 'Note' })).toHaveAccessibleDescription('note is too long')
    })

    it('a 422 on the change picker shows next to the picker', async () => {
      mockReview({
        decision: () => ({
          status: 422,
          body: { code: 'category_inactive', message: 'category is inactive', field: 'category_id' },
        }),
      })
      renderReview()
      await userEvent.selectOptions(await screen.findByRole('combobox', { name: 'Change to category' }), 'Article')
      await userEvent.click(screen.getByRole('button', { name: 'Change' }))
      expect(await screen.findByRole('combobox', { name: 'Change to category' })).toHaveAccessibleDescription(
        'category is inactive',
      )
    })
  })

  describe('decision panel layout', () => {
    it('holds Accept, the Change picker and button, and Discard in one action group, in that order', async () => {
      mockReview()
      renderReview()
      const actions = await screen.findByRole('group', { name: 'Actions' })
      expect(within(actions).getAllByRole('button').map((b) => b.textContent)).toEqual(['Accept', 'Change', 'Discard'])
      expect(within(actions).getByRole('combobox', { name: 'Change to category' })).toBeInTheDocument()
      expect(actions).toHaveClass('flex-wrap')
    })

    it('explains the transcript problem box and keeps every action enabled while it is ticked', async () => {
      const m = mockReview()
      renderReview()
      const box = await screen.findByRole('checkbox', { name: 'Transcript problem' })
      expect(box).toHaveAccessibleDescription('Recorded with your decision: tick it, then Accept, Change or Discard.')
      await userEvent.click(box)
      const actions = screen.getByRole('group', { name: 'Actions' })
      expect(within(actions).getByRole('button', { name: 'Accept' })).toBeEnabled()
      expect(within(actions).getByRole('button', { name: 'Discard' })).toBeEnabled()
      await userEvent.click(within(actions).getByRole('button', { name: 'Accept' }))
      await title('REC002.mp3')
      expect(posts(m, '/decision')[0].body).toMatchObject({ action: 'accept', transcript_issue: true })
    })
  })

  describe('transcript problem and note', () => {
    it('are sent with the decision and cleared for the next item', async () => {
      const m = mockReview()
      renderReview()
      const note = await screen.findByRole('textbox', { name: 'Note' })
      expect(note).toHaveAttribute('maxlength', '500')
      await userEvent.click(screen.getByRole('checkbox', { name: 'Transcript problem' }))
      await userEvent.type(note, '  Kubernetes heard as cooper nettys ')
      expect(screen.getByText('36/500')).toBeInTheDocument()
      await userEvent.click(screen.getByRole('button', { name: 'Accept' }))

      await title('REC002.mp3')
      expect(posts(m, '/decision')[0].body).toMatchObject({
        action: 'accept',
        transcript_issue: true,
        note: 'Kubernetes heard as cooper nettys',
      })
      expect(screen.getByRole('checkbox', { name: 'Transcript problem' })).not.toBeChecked()
      expect(screen.getByRole('textbox', { name: 'Note' })).toHaveValue('')
    })

    it('are sent with a discard too', async () => {
      const m = mockReview()
      renderReview()
      await userEvent.click(await screen.findByRole('checkbox', { name: 'Transcript problem' }))
      await userEvent.type(screen.getByRole('textbox', { name: 'Note' }), 'only static')
      await userEvent.click(screen.getByRole('button', { name: 'Discard' }))
      await title('REC002.mp3')
      expect(posts(m, '/decision')[0].body).toEqual({
        action: 'discard',
        expected_status: 'pending',
        transcript_issue: true,
        note: 'only static',
      })
    })

    it('are cleared when another item is selected', async () => {
      mockReview()
      renderReview()
      await userEvent.type(await screen.findByRole('textbox', { name: 'Note' }), 'half written')
      await userEvent.click(screen.getByRole('checkbox', { name: 'Transcript problem' }))
      await userEvent.click(within(screen.getByRole('list', { name: 'Review items' })).getAllByRole('button')[1])
      await title('REC002.mp3')
      expect(screen.getByRole('textbox', { name: 'Note' })).toHaveValue('')
      expect(screen.getByRole('checkbox', { name: 'Transcript problem' })).not.toBeChecked()
    })
  })

  describe('shortcuts', () => {
    it('ignore a, c and d typed in the note, and a, c, d, j and k in a select', async () => {
      const m = mockReview()
      renderReview()
      const note = await screen.findByRole('textbox', { name: 'Note' })
      await userEvent.type(note, 'acd jk')
      expect(note).toHaveValue('acd jk')
      const picker = screen.getByRole('combobox', { name: 'Change to category' })
      picker.focus()
      await userEvent.keyboard('adjk')
      expect(posts(m, '/decision')).toHaveLength(0)
      expect(screen.getByRole('heading', { name: 'REC001.mp3' })).toBeInTheDocument()
    })

    it('work outside text fields: j and k move, c focuses Change, a accepts, d discards', async () => {
      const m = mockReview()
      renderReview()
      await title('REC001.mp3')
      await userEvent.keyboard('j')
      expect(await title('REC002.mp3')).toBeInTheDocument()
      await userEvent.keyboard('j') // already at the last item
      expect(screen.getByRole('heading', { name: 'REC002.mp3' })).toBeInTheDocument()
      await userEvent.keyboard('k')
      expect(await title('REC001.mp3')).toBeInTheDocument()
      await userEvent.keyboard('c')
      expect(screen.getByRole('combobox', { name: 'Change to category' })).toHaveFocus()
      await userEvent.click(document.body)
      await userEvent.keyboard('a')
      await title('REC002.mp3')
      expect(posts(m, '/decision')[0]).toMatchObject({
        path: `/api/review/items/${SUG1}/decision`,
        body: { action: 'accept' },
      })
      await userEvent.keyboard('d')
      await screen.findByText('Nothing to review in this queue.')
      expect(posts(m, '/decision')[1]).toMatchObject({
        path: `/api/review/items/${SUG2}/decision`,
        body: { action: 'discard' },
      })
    })

    it('ignore keys with a modifier', async () => {
      const m = mockReview()
      renderReview()
      await title('REC001.mp3')
      await userEvent.keyboard('{Control>}a{/Control}A')
      expect(posts(m, '/decision')).toHaveLength(0)
    })

    it('are off while the bulk confirmation is open', async () => {
      const m = mockReview()
      renderReview()
      await userEvent.click(await button('Accept all shown'))
      await userEvent.keyboard('a')
      expect(posts(m, '/decision')).toHaveLength(0)
    })

    it('a is a no-op for an item without a suggested category', async () => {
      const m = mockReview({ queues: { high: [reviewRow({ best_category_id: null, best_category_name: null })] } })
      renderReview()
      await title('REC001.mp3')
      expect(screen.getByRole('button', { name: 'Accept' })).toBeDisabled()
      await userEvent.keyboard('a')
      expect(posts(m, '/decision')).toHaveLength(0)
    })

    it('can be turned off with the Keyboard shortcuts checkbox, which is remembered in this browser', async () => {
      const m = mockReview()
      const first = renderReview()
      await title('REC001.mp3')
      const toggle = screen.getByRole('checkbox', { name: /Keyboard shortcuts/ })
      expect(toggle).toBeChecked()
      await userEvent.click(toggle)
      expect(toggle).not.toBeChecked()
      expect(window.localStorage.getItem('voiceintake.review.shortcuts')).toBe('off')
      await userEvent.click(document.body)
      await userEvent.keyboard('jad')
      expect(posts(m, '/decision')).toHaveLength(0)
      expect(screen.getByRole('heading', { name: 'REC001.mp3' })).toBeInTheDocument()

      first.unmount() // a new page view starts with the saved choice
      renderReview()
      await title('REC001.mp3')
      const again = screen.getByRole('checkbox', { name: /Keyboard shortcuts/ })
      expect(again).not.toBeChecked()
      await userEvent.click(again)
      await userEvent.click(document.body)
      await userEvent.keyboard('j')
      expect(await title('REC002.mp3')).toBeInTheDocument()
      await userEvent.keyboard('d')
      expect(await title('REC001.mp3')).toBeInTheDocument() // REC002 was discarded
      expect(posts(m, '/decision')).toHaveLength(1)
      expect(posts(m, '/decision')[0].path).toBe(`/api/review/items/${SUG2}/decision`)
    })

    it('work without storage, with the shortcuts on', async () => {
      vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
        throw new Error('blocked')
      })
      vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
        throw new Error('blocked')
      })
      mockReview()
      renderReview()
      await title('REC001.mp3')
      const toggle = screen.getByRole('checkbox', { name: /Keyboard shortcuts/ })
      expect(toggle).toBeChecked()
      await userEvent.click(toggle)
      expect(toggle).not.toBeChecked()
    })

    it('keep working after a click on a list row or a decision button', async () => {
      const m = mockReview()
      renderReview()
      await title('REC001.mp3')
      await userEvent.click(within(screen.getByRole('list', { name: 'Review items' })).getAllByRole('button')[0])
      await userEvent.keyboard('j')
      expect(await title('REC002.mp3')).toBeInTheDocument()
      expect(within(screen.getByRole('list', { name: 'Review items' })).getAllByRole('button')[1]).toHaveAttribute(
        'aria-current',
        'true',
      )
      screen.getByRole('button', { name: 'Discard' }).focus()
      expect(screen.getByRole('button', { name: 'Discard' })).toHaveFocus()
      await userEvent.keyboard('k')
      expect(await title('REC001.mp3')).toBeInTheDocument()
      expect(posts(m, '/decision')).toHaveLength(0)
    })

    it('do not fire while focus is on a media element, a link or a tab', async () => {
      const m = mockReview()
      const { container } = renderReview()
      await title('REC001.mp3')
      const audio = await waitFor(() => {
        const el = container.querySelector('audio')
        expect(el).not.toBeNull()
        return el!
      })
      fireEvent.keyDown(audio, { key: 'a' })
      fireEvent.keyDown(audio, { key: 'j' })
      fireEvent.keyDown(screen.getByRole('link', { name: 'Full transcript' }), { key: 'j' })
      fireEvent.keyDown(screen.getByRole('link', { name: 'Recording detail' }), { key: 'a' })
      fireEvent.keyDown(screen.getByRole('tab', { name: /^Low/ }), { key: 'j' })
      expect(posts(m, '/decision')).toHaveLength(0)
      expect(screen.getByRole('heading', { name: 'REC001.mp3' })).toBeInTheDocument()
      fireEvent.keyDown(document.body, { key: 'j' }) // the same key elsewhere still works
      expect(await title('REC002.mp3')).toBeInTheDocument()
    })

    it('isTypingTarget recognises text fields and contenteditable', () => {
      const editable = document.createElement('div')
      editable.setAttribute('contenteditable', 'true')
      const inner = document.createElement('span')
      editable.append(inner)
      const off = document.createElement('div')
      off.setAttribute('contenteditable', 'false')
      expect(isTypingTarget(inner)).toBe(true)
      expect(isTypingTarget(document.createElement('input'))).toBe(true)
      expect(isTypingTarget(document.createElement('textarea'))).toBe(true)
      expect(isTypingTarget(document.createElement('select'))).toBe(true)
      expect(isTypingTarget(off)).toBe(false)
      expect(isTypingTarget(document.createElement('button'))).toBe(false)
      expect(isTypingTarget(null)).toBe(false)
    })
  })

  describe('selection', () => {
    const item = (n: number) =>
      reviewRow({
        id: `aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaa0${n}`,
        recording_id: `bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbb0${n}`,
        original_name: `ITEM${n}.mp3`,
      })
    const listRows = () => within(screen.getByRole('list', { name: 'Review items' })).getAllByRole('button')

    it('picks the item after the selected one when it leaves, even after earlier items left the queue', async () => {
      const all = [1, 2, 3, 4, 5].map(item)
      let queue = all
      mockReview({
        queues: { high: all },
        extra: {
          'GET /api/review/items': () => ({ body: itemList(queue) }),
          'GET /api/config': { body: { UI_POLL_S: 0.05 } },
          'GET /api/stats': { body: stats({ active_jobs: 1 }) },
        },
      })
      renderReview()
      await title('ITEM1.mp3')
      await userEvent.click(listRows()[2])
      await title('ITEM3.mp3')

      queue = all.filter((r) => r.original_name !== 'ITEM1.mp3') // an item before the selected one leaves
      await waitFor(() => expect(listRows()).toHaveLength(4))
      expect(screen.getByRole('heading', { name: 'ITEM3.mp3' })).toBeInTheDocument()

      queue = queue.filter((r) => r.original_name !== 'ITEM3.mp3') // now the selected one leaves
      expect(await title('ITEM4.mp3')).toBeInTheDocument()
      expect(listRows()).toHaveLength(3)

      // the successor shown is remembered as the selection: when an item before it leaves, it stays in view with the note
      await userEvent.type(screen.getByRole('textbox', { name: /Note/ }), 'half typed')
      queue = queue.filter((r) => r.original_name !== 'ITEM2.mp3')
      await waitFor(() => expect(listRows()).toHaveLength(2))
      expect(screen.getByRole('heading', { name: 'ITEM4.mp3' })).toBeInTheDocument()
      expect(screen.getByRole('textbox', { name: /Note/ })).toHaveValue('half typed')
    })

    it('remembers the first item shown on load, so an item leaving before it does not switch the view', async () => {
      const all = [1, 2, 3].map(item)
      let queue = all.slice(1)
      mockReview({
        queues: { high: all },
        extra: {
          'GET /api/review/items': () => ({ body: itemList(queue) }),
          'GET /api/config': { body: { UI_POLL_S: 0.05 } },
          'GET /api/stats': { body: stats({ active_jobs: 1 }) },
        },
      })
      renderReview()
      await title('ITEM2.mp3') // shown, never clicked
      queue = all // a newly tagged item lands before it
      await waitFor(() => expect(listRows()).toHaveLength(3))
      expect(screen.getByRole('heading', { name: 'ITEM2.mp3' })).toBeInTheDocument()
    })
  })

  describe('while a decision is pending', () => {
    it('ignores row, key and tab changes, sends no second decision and still shows the first one\'s result', async () => {
      const m = mockReview({
        decision: (_id, _body, decided) => {
          decided.add(SUG1) // reviewed in another tab
          return staleReply
        },
      })
      renderReview()
      await title('REC001.mp3')
      const hold = holdRequests((r) => r.method === 'POST' && r.url.endsWith('/decision'))
      await userEvent.click(screen.getByRole('button', { name: 'Accept' }))
      await waitFor(() => expect(hold.started).toBe(1))
      expect(screen.getByRole('button', { name: 'Accept' })).toBeDisabled()
      expect(screen.getByRole('button', { name: 'Discard' })).toBeDisabled()

      const rows = within(screen.getByRole('list', { name: 'Review items' })).getAllByRole('button')
      expect(rows[0]).toHaveAttribute('aria-disabled', 'true')
      await userEvent.click(rows[0]) // the current row: used to reset the mutation and re-enable the controls
      expect(screen.getByRole('button', { name: 'Accept' })).toBeDisabled()
      await userEvent.click(rows[1])
      await userEvent.keyboard('jkad')
      await userEvent.click(screen.getByRole('tab', { name: /^New/ }))
      expect(rows[0]).toHaveAttribute('aria-current', 'true')
      expect(screen.getByRole('tab', { name: /^High/ })).toHaveAttribute('aria-selected', 'true')
      expect(screen.getByRole('tab', { name: /^New/ })).toHaveAttribute('aria-disabled', 'true')
      expect(hold.started).toBe(1)

      hold.release()
      expect(await screen.findByText(/This item changed since you opened it/)).toBeInTheDocument()
      expect(posts(m, '/decision')).toHaveLength(1)
      expect(await title('REC002.mp3')).toBeInTheDocument()
    })
  })

  describe('new category', () => {
    it('Accept new and Reject new appear on the New tab only', async () => {
      mockReview()
      renderReview()
      await title('REC001.mp3')
      expect(screen.queryByRole('button', { name: 'Accept new' })).toBeNull()
      expect(screen.queryByRole('button', { name: 'Reject new' })).toBeNull()
      expect(screen.queryByRole('textbox', { name: 'New category name' })).toBeNull()
      await userEvent.click(screen.getByRole('tab', { name: /^New/ }))
      expect(await screen.findByRole('button', { name: 'Accept new' })).toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Reject new' })).toBeDisabled()
      expect(screen.getByText('Home Renovation', { selector: 'span.font-medium' })).toBeInTheDocument()
      await userEvent.click(screen.getByRole('tab', { name: /^Low/ }))
      expect(await screen.findByText('Nothing to review in this queue.')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Accept new' })).toBeNull()
    })

    it('prefills the form from the proposal, and shows reserved_name inline on the name', async () => {
      const m = mockReview({
        decision: (_id, body) =>
          body.new_category?.name === 'Other'
            ? {
                status: 422,
                body: {
                  code: 'reserved_name',
                  message: "'Other' is a reserved name; pick a specific one",
                  field: 'name',
                },
              }
            : { body: decisionResponse() },
      })
      renderReview()
      await userEvent.click(await screen.findByRole('tab', { name: /^New/ }))
      const name = await screen.findByRole('textbox', { name: 'New category name' })
      expect(name).toHaveValue('Home Renovation')
      expect(screen.getByRole('combobox', { name: 'New category kind' })).toHaveValue('project')
      expect(screen.getByRole('textbox', { name: 'New category description' })).toHaveValue(
        'Notes about the house renovation',
      )

      await userEvent.clear(name)
      await userEvent.type(name, 'Other')
      await userEvent.click(screen.getByRole('button', { name: 'Accept new' }))
      expect(await screen.findByText("'Other' is a reserved name; pick a specific one")).toBeInTheDocument()
      expect(name).toHaveAccessibleDescription("'Other' is a reserved name; pick a specific one")
      expect(name).toHaveAttribute('aria-invalid', 'true')
      expect(screen.queryByText(/reserved_name:/)).toBeNull() // inline, not the generic banner
      expect(posts(m, '/decision')[0].body).toEqual({
        action: 'accept_new',
        new_category: { name: 'Other', kind: 'project', description: 'Notes about the house renovation' },
        expected_status: 'pending',
        transcript_issue: false,
        note: null,
      })

      // the item is still pending: fix the name, change the kind and accept
      await userEvent.clear(name)
      await userEvent.type(name, 'Home Reno{Enter}')
      await waitFor(() => expect(posts(m, '/decision')).toHaveLength(2))
      expect(posts(m, '/decision')[1].body).toMatchObject({
        action: 'accept_new',
        new_category: { name: 'Home Reno' },
      })
      expect(await screen.findByText('Nothing to review in this queue.')).toBeInTheDocument()
    })

    it('rejects a proposal in favour of an existing category', async () => {
      const m = mockReview()
      renderReview()
      await userEvent.click(await screen.findByRole('tab', { name: /^New/ }))
      await userEvent.selectOptions(
        await screen.findByRole('combobox', { name: 'Use existing category instead' }),
        'Article',
      )
      await userEvent.click(screen.getByRole('button', { name: 'Reject new' }))
      await screen.findByText('Nothing to review in this queue.')
      expect(posts(m, '/decision')[0].body).toEqual({
        action: 'reject_new',
        category_id: CAT_ARTICLE,
        expected_status: 'pending',
        transcript_issue: false,
        note: null,
      })
    })

    it('a 422 on the reject picker shows next to it, and a bad kind next to the kind', async () => {
      let field = 'category_id'
      mockReview({
        decision: () => ({ status: 422, body: { code: 'validation_error', message: `bad ${field}`, field } }),
      })
      renderReview()
      await userEvent.click(await screen.findByRole('tab', { name: /^New/ }))
      await userEvent.selectOptions(
        await screen.findByRole('combobox', { name: 'Use existing category instead' }),
        'Article',
      )
      await userEvent.click(screen.getByRole('button', { name: 'Reject new' }))
      expect(
        await screen.findByRole('combobox', { name: 'Use existing category instead' }),
      ).toHaveAccessibleDescription('bad category_id')
      field = 'kind'
      await userEvent.click(screen.getByRole('button', { name: 'Accept new' }))
      expect(await screen.findByRole('combobox', { name: 'New category kind' })).toHaveAccessibleDescription('bad kind')
      field = 'description'
      await userEvent.selectOptions(screen.getByRole('combobox', { name: 'New category kind' }), 'article')
      await userEvent.click(screen.getByRole('button', { name: 'Accept new' }))
      expect(await screen.findByRole('textbox', { name: 'New category description' })).toHaveAccessibleDescription(
        'bad description',
      )
    })
  })

  describe('bulk accept', () => {
    it('asks for confirmation, then shows how many were accepted and skipped', async () => {
      const m = mockReview()
      renderReview()
      await userEvent.click(await button('Accept all shown'))
      expect(screen.getByRole('group', { name: 'Confirm bulk accept' })).toHaveTextContent('Accept the 2 shown')
      expect(posts(m, '/bulk-accept')).toHaveLength(0)

      await userEvent.click(screen.getByRole('button', { name: 'Cancel' }))
      expect(posts(m, '/bulk-accept')).toHaveLength(0)

      await userEvent.click(screen.getByRole('button', { name: 'Accept all shown' }))
      await userEvent.click(screen.getByRole('button', { name: 'Confirm accept all' }))
      expect(await screen.findByText('Accepted 1, skipped 1.')).toBeInTheDocument()
      expect(posts(m, '/bulk-accept')).toHaveLength(1)
      expect(posts(m, '/bulk-accept')[0].body).toEqual({ ids: [SUG1, SUG2] })
      expect(screen.queryByRole('group', { name: 'Confirm bulk accept' })).toBeNull()
    })

    it('locks single decisions and the tabs while it runs, and is locked while a decision runs', async () => {
      mockReview()
      renderReview()
      await title('REC001.mp3')
      const bulkHold = holdRequests((r) => r.method === 'POST' && r.url.endsWith('/bulk-accept'))
      await userEvent.click(screen.getByRole('button', { name: 'Accept all shown' }))
      await userEvent.click(screen.getByRole('button', { name: 'Confirm accept all' }))
      await waitFor(() => expect(bulkHold.started).toBe(1))
      expect(screen.getByRole('button', { name: 'Accept' })).toBeDisabled()
      expect(screen.getByRole('button', { name: 'Discard' })).toBeDisabled()
      expect(screen.getByRole('tab', { name: /^New/ })).toHaveAttribute('aria-disabled', 'true')
      await userEvent.click(screen.getByRole('tab', { name: /^New/ }))
      expect(screen.getByRole('tab', { name: /^High/ })).toHaveAttribute('aria-selected', 'true')
      bulkHold.release()
      expect(await screen.findByText('Accepted 1, skipped 1.')).toBeInTheDocument()
    })

    it('cannot start while a single decision is pending', async () => {
      const m = mockReview()
      renderReview()
      await title('REC001.mp3')
      const hold = holdRequests((r) => r.method === 'POST' && r.url.endsWith('/decision'))
      await userEvent.click(screen.getByRole('button', { name: 'Accept' }))
      await waitFor(() => expect(hold.started).toBe(1))
      expect(screen.getByRole('button', { name: 'Accept all shown' })).toBeDisabled()
      hold.release()
      await waitFor(() => expect(posts(m, '/decision')).toHaveLength(1))
      expect(posts(m, '/bulk-accept')).toHaveLength(0)
    })

    it('is offered on the High tab only', async () => {
      mockReview()
      renderReview()
      expect(await button('Accept all shown')).toBeInTheDocument()
      await userEvent.click(screen.getByRole('tab', { name: /^New/ }))
      await screen.findByRole('button', { name: 'Accept new' })
      expect(screen.queryByRole('button', { name: 'Accept all shown' })).toBeNull()
    })

    it('a changed queue (409) says nothing was accepted', async () => {
      mockReview({ extra: { 'POST /api/review/bulk-accept': staleReply } })
      renderReview()
      await userEvent.click(await button('Accept all shown'))
      await userEvent.click(screen.getByRole('button', { name: 'Confirm accept all' }))
      expect(await screen.findByText(/nothing was accepted/)).toBeInTheDocument()
    })

    it('other errors are shown as an error', async () => {
      mockReview({
        extra: {
          'POST /api/review/bulk-accept': {
            status: 404,
            body: { code: 'not_found', message: 'review item not found', field: null },
          },
        },
      })
      renderReview()
      await userEvent.click(await button('Accept all shown'))
      await userEvent.click(screen.getByRole('button', { name: 'Confirm accept all' }))
      expect(await screen.findByRole('alert')).toHaveTextContent('not_found: review item not found')
    })
  })

  describe('re-tag', () => {
    const flaggedSummary = reviewSummary({ flagged: { high: 1, low: 0, new: 0 } })

    it('re-tags one flagged item', async () => {
      const m = mockReview({ queues: { high: [reviewRow({ category_edited: true })] }, summary: flaggedSummary })
      renderReview()
      await userEvent.click(await button('Re-tag'))
      expect(await screen.findByText(/Re-tag queued/)).toBeInTheDocument()
      expect(posts(m, '/retag')).toHaveLength(1)
      expect(posts(m, '/retag')[0].path).toBe(`/api/review/items/${SUG1}/retag`)
    })

    it('a 409 on re-tag says the item changed', async () => {
      mockReview({
        queues: { high: [reviewRow({ category_edited: true })] },
        summary: flaggedSummary,
        extra: { [`POST /api/review/items/${SUG1}/retag`]: staleReply },
      })
      renderReview()
      await userEvent.click(await button('Re-tag'))
      expect(await screen.findByText(/was not re-tagged/)).toBeInTheDocument()
    })

    it('another error on re-tag is shown as an error', async () => {
      mockReview({
        queues: { high: [reviewRow({ category_edited: true })] },
        summary: flaggedSummary,
        extra: {
          [`POST /api/review/items/${SUG1}/retag`]: {
            status: 500,
            body: { code: 'db_error', message: 'database error', field: null },
          },
        },
      })
      renderReview()
      await userEvent.click(await button('Re-tag'))
      expect(await screen.findByRole('alert')).toHaveTextContent('db_error: database error')
    })

    it('re-tags all flagged items of the queue', async () => {
      const m = mockReview({
        queues: { high: [reviewRow({ category_edited: true }), reviewRow2()] },
        summary: flaggedSummary,
      })
      renderReview()
      await userEvent.click(await button('Re-tag all flagged'))
      expect(await screen.findByText('Queued 2 re-tag jobs for the high queue.')).toBeInTheDocument()
      expect(posts(m, '/retag-flagged')).toHaveLength(1)
      expect(posts(m, '/retag-flagged')[0].body).toEqual({ bucket: 'high' })
    })

    it('shows no re-tag controls when nothing is flagged', async () => {
      mockReview()
      renderReview()
      await title('REC001.mp3')
      expect(screen.queryByRole('button', { name: 'Re-tag' })).toBeNull()
      expect(screen.queryByRole('button', { name: 'Re-tag all flagged' })).toBeNull()
    })

    it('shows an error when re-tag all flagged fails', async () => {
      mockReview({
        summary: flaggedSummary,
        extra: {
          'POST /api/review/retag-flagged': {
            status: 500,
            body: { code: 'db_error', message: 'database error', field: null },
          },
        },
      })
      renderReview()
      await userEvent.click(await button('Re-tag all flagged'))
      expect(await screen.findByRole('alert')).toHaveTextContent('db_error: database error')
    })
  })
})
