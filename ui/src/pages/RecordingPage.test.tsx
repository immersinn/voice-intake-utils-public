// SPDX-License-Identifier: AGPL-3.0-or-later
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  CAT_ID,
  ID1,
  SUG2,
  TR0,
  TR1,
  assignment,
  detail,
  review,
  runDetail,
  suggestion,
  transcriptDetail,
  transcriptSummary,
} from '../test/fixtures'
import { mockFetch } from '../test/mockFetch'
import { renderAt } from '../test/render'

afterEach(() => vi.unstubAllGlobals())
const path = `/api/recordings/${ID1}`

describe('RecordingPage', () => {
  it('renders fields, timeline, audio and empty states', async () => {
    mockFetch({
      'GET /api/config': { body: { JAEGER_URL: 'http://j' } },
      [`GET ${path}`]: {
        body: detail({
          timeline: [
            { at: '2026-03-05T10:00:00', event: 'pulled', detail: null, error_code: null },
            { at: '2026-03-05T10:01:00', event: 'archive_failed', detail: 'ro', error_code: 'archive_error' },
          ],
          transfer_items: runDetail().items,
        }),
      },
    })
    const { container } = renderAt(`/recordings/${ID1}`)
    expect(await screen.findByRole('heading', { name: 'REC001.mp3' })).toBeInTheDocument()
    expect(screen.getByText('FOLDER_A/archived/REC001.mp3')).toBeInTheDocument()
    expect(screen.getAllByText('FOLDER_A/REC001.mp3').length).toBeGreaterThan(0)
    expect(screen.getByText('1:15')).toBeInTheDocument()
    expect(screen.getByText('2.0 KiB')).toBeInTheDocument()
    expect(screen.getByText('[archive_error]')).toBeInTheDocument()
    expect(container.querySelector('audio')).toHaveAttribute('src', `${path}/audio`)
    expect(await screen.findByRole('link', { name: 'trace' })).toHaveAttribute('href', 'http://j/trace/abc123')
    expect(screen.getByText('No suggestions yet.')).toBeInTheDocument()
    expect(screen.getByText('No reviews yet.')).toBeInTheDocument()
    expect(screen.getByText('Not assigned to a category.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Un-discard' })).toBeNull()
    expect(screen.getByText('archive_error: read-only')).toBeInTheDocument()
  })

  it('renders populated sections', async () => {
    mockFetch({
      'GET /api/config': { body: {} },
      [`GET /api/transcripts/${TR1}`]: { body: transcriptDetail() },
      [`GET ${path}`]: {
        body: detail({
          transcripts: [transcriptSummary()],
          suggestions: [suggestion()],
          reviews: [review()],
          assignment: assignment(),
          error_code: 'llm_error',
          error_message: 'boom',
        }),
      },
    })
    renderAt(`/recordings/${ID1}`)
    expect(await screen.findByText('Journal (v2)', { selector: 'span' })).toBeInTheDocument()
    expect(screen.queryByText(/Arrives in milestone/)).toBeNull()
    expect(screen.queryByText('No suggestions yet.')).toBeNull()
    expect(screen.getAllByTestId('suggestion-row')).toHaveLength(1)
    expect(screen.getAllByTestId('review-row')).toHaveLength(1)
    expect(screen.getByRole('alert')).toHaveTextContent('llm_error: boom')
  })

  describe('tagging sections', () => {
    const when = (iso: string) => new Date(iso).toLocaleString()
    const cellTexts = (row: HTMLElement) => within(row).getAllByRole('cell').map((c) => c.textContent)
    const open = async (over: Parameters<typeof detail>[0]) => {
      mockFetch({ 'GET /api/config': { body: {} }, [`GET ${path}`]: { body: detail(over) } })
      renderAt(`/recordings/${ID1}`)
      return screen.findByRole('heading', { name: 'REC001.mp3' })
    }

    it('lists every suggestion with bucket, category and version, confidence, status, proposal and date', async () => {
      await open({
        suggestions: [
          suggestion(),
          suggestion({
            id: SUG2,
            status: 'superseded',
            created_at: '2026-03-04T09:00:00',
            bucket: 'new',
            confidence: 0.4,
            best_category_name: 'Article',
            best_category_version: 1,
            proposed_category: {
              name: 'Recipes',
              kind: 'article',
              description: 'Cooking notes',
              rationale: 'mentions a sauce',
            },
          }),
          suggestion({ id: ID1, status: 'reviewed', bucket: null, confidence: null, best_category_name: null, best_category_version: null }),
        ],
      })
      const section = await screen.findByRole('region', { name: 'Suggestions' })
      expect(within(section).getAllByRole('columnheader').map((h) => h.textContent)).toEqual([
        'Created', 'Bucket', 'Best category', 'Confidence', 'Status', 'Proposal', '',
      ])
      const rows = within(section).getAllByTestId('suggestion-row')
      expect(cellTexts(rows[0])).toEqual([when('2026-03-05T10:06:00'), 'high', 'Journal (v2)', '91%', 'pending', '–', 'review'])
      expect(within(rows[0]).getByTestId('chip-pending')).toBeInTheDocument()
      expect(cellTexts(rows[1])).toEqual([
        when('2026-03-04T09:00:00'), 'new', 'Article (v1)', '40%', 'superseded',
        'Recipes (article)Cooking notesmentions a sauce', '',
      ])
      expect(cellTexts(rows[2])).toEqual([when('2026-03-05T10:06:00'), '–', '–', '–', 'reviewed', '–', ''])
    })

    it('links only a pending suggestion to the review queue', async () => {
      await open({ suggestions: [suggestion(), suggestion({ id: SUG2, status: 'reviewed' })] })
      const rows = await screen.findAllByTestId('suggestion-row')
      expect(within(rows[0]).getByRole('link', { name: 'review' })).toHaveAttribute('href', '/review')
      expect(within(rows[1]).queryByRole('link', { name: 'review' })).toBeNull()
    })

    it('lists every review with action, category and version, method, transcript problem, note, reviewer and date', async () => {
      await open({
        reviews: [
          review({ action: 'change', method: 'single', transcript_issue: true, note: 'second voice is unclear', final_category_name: 'Article', final_category_version: 1 }),
          review({ id: SUG2, action: 'accept', method: 'bulk', reviewed_at: '2026-03-05T08:00:00' }),
          review({
            id: ID1, action: 'discard', final_category_id: null, final_category_name: null, final_category_version: null,
            transcript_issue: true, note: '<b>silence</b>', reviewer: null, method: null, reviewed_at: '2026-03-04T08:00:00',
          }),
        ],
      })
      const section = await screen.findByRole('region', { name: 'Reviews' })
      expect(within(section).getAllByRole('columnheader').map((h) => h.textContent)).toEqual([
        'Date', 'Action', 'Final category', 'Method', 'Transcript problem', 'Note', 'Reviewer',
      ])
      const rows = within(section).getAllByTestId('review-row')
      expect(cellTexts(rows[0])).toEqual([
        when('2026-03-06T09:00:00'), 'change', 'Article (v1)', 'single', 'yes', 'second voice is unclear', 'immersinn',
      ])
      expect(cellTexts(rows[1])).toEqual([when('2026-03-05T08:00:00'), 'accept', 'Journal (v2)', 'bulk', '–', '–', 'immersinn'])
      // a discard has no category; the note is shown as text, never as markup
      expect(cellTexts(rows[2])).toEqual([when('2026-03-04T08:00:00'), 'discard', '–', '–', 'yes', '<b>silence</b>', '–'])
      expect(within(rows[2]).queryByText('silence', { selector: 'b' })).toBeNull()
    })

    it('shows the current assignment with its category, version and date', async () => {
      await open({ assignment: assignment({ category_name: null, category_id: CAT_ID, category_version: 3 }) })
      const section = await screen.findByRole('region', { name: 'Assignment' })
      expect(section).toHaveTextContent(`${CAT_ID} (v3) assigned ${new Date('2026-03-06T09:00:00').toLocaleString()}`)
      expect(screen.queryByText('Not assigned to a category.')).toBeNull()
    })

    it('shows the un-discard action next to a discard review, and keeps the tagging history', async () => {
      await open({
        discarded_at: '2026-03-06T10:00:00',
        pipeline_stage: 'discarded',
        reviews: [review({ action: 'discard', final_category_id: null, final_category_name: null, final_category_version: null })],
        suggestions: [suggestion({ status: 'reviewed' })],
      })
      expect(await screen.findByRole('button', { name: 'Un-discard' })).toBeEnabled()
      expect(screen.getByText(/^Discarded /)).toBeInTheDocument()
      expect(screen.getAllByTestId('review-row')).toHaveLength(1)
      expect(screen.getAllByTestId('suggestion-row')).toHaveLength(1)
    })

    it('reads a discard review that was undone as "discard (undone <date>)" and its timeline events', async () => {
      await open({
        pipeline_stage: 'tagging',
        reviews: [
          review({
            action: 'discard', final_category_id: null, final_category_name: null, final_category_version: null,
            undone_at: '2026-03-07T11:00:00',
          }),
        ],
        timeline: [
          { at: '2026-03-06T10:00:00', event: 'discarded', detail: null, error_code: null },
          { at: '2026-03-07T11:00:00', event: 'undiscarded', detail: null, error_code: null },
        ],
      })
      const row = await screen.findByTestId('review-row')
      expect(cellTexts(row)[1]).toBe(`discard (undone ${when('2026-03-07T11:00:00')})`)
      expect(screen.getByText('undiscarded')).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: 'Un-discard' })).toBeNull()
    })
  })

  it('un-discards', async () => {
    let discarded = true
    const m = mockFetch({
      'GET /api/config': { body: {} },
      [`GET ${path}`]: () => ({ body: detail({ discarded_at: discarded ? '2026-03-06T10:00:00' : null }) }),
      [`POST ${path}/undiscard`]: () => {
        discarded = false
        return { body: detail() }
      },
    })
    renderAt(`/recordings/${ID1}`)
    await userEvent.click(await screen.findByRole('button', { name: 'Un-discard' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Un-discard' })).toBeNull())
    expect(m.count('POST', `${path}/undiscard`)).toBe(1)
  })

  it('409 on un-discard shows the refreshed notice', async () => {
    mockFetch({
      'GET /api/config': { body: {} },
      [`GET ${path}`]: { body: detail({ discarded_at: '2026-03-06T10:00:00' }) },
      [`POST ${path}/undiscard`]: { status: 409, body: { code: 'stale_status', message: 'not discarded', field: null } },
    })
    renderAt(`/recordings/${ID1}`)
    await userEvent.click(await screen.findByRole('button', { name: 'Un-discard' }))
    expect(await screen.findByText('state changed, refreshed')).toBeInTheDocument()
  })

  it('409 on un-discard shows the notice even when the refetch clears discarded_at', async () => {
    let discarded = true
    mockFetch({
      'GET /api/config': { body: {} },
      [`GET ${path}`]: () => ({ body: detail({ discarded_at: discarded ? '2026-03-06T10:00:00' : null }) }),
      [`POST ${path}/undiscard`]: () => {
        discarded = false
        return { status: 409, body: { code: 'stale_status', message: 'not discarded', field: null } }
      },
    })
    renderAt(`/recordings/${ID1}`)
    await userEvent.click(await screen.findByRole('button', { name: 'Un-discard' }))
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Un-discard' })).toBeNull())
    expect(screen.getByText('state changed, refreshed')).toBeInTheDocument()
  })

  it('shows a 404 state', async () => {
    mockFetch({
      'GET /api/config': { body: {} },
      [`GET ${path}`]: { status: 404, body: { code: 'not_found', message: 'recording not found', field: null } },
    })
    renderAt(`/recordings/${ID1}`)
    expect(await screen.findByRole('heading', { name: 'Recording not found' })).toBeInTheDocument()
  })

  it('shows other errors in a banner', async () => {
    mockFetch({
      'GET /api/config': { body: {} },
      [`GET ${path}`]: { status: 500, body: { code: 'db_error', message: 'down', field: null } },
    })
    renderAt(`/recordings/${ID1}`)
    expect(await screen.findByRole('alert')).toHaveTextContent('db_error: down')
  })

  describe('transcript panel', () => {
    it('shows facts, segments, markdown link, trace link, older versions and seeks', async () => {
      const m = mockFetch({
        'GET /api/config': { body: { JAEGER_URL: 'http://j' } },
        [`GET /api/transcripts/${TR1}`]: { body: transcriptDetail() },
        [`GET ${path}`]: {
          body: detail({
            transcripts: [
              transcriptSummary(),
              transcriptSummary({ id: TR0, version: 1, status: 'superseded', engine: 'whisper', model_name: 'small.en' }),
            ],
          }),
        },
      })
      const { container } = renderAt(`/recordings/${ID1}`)
      expect(await screen.findByText('hello there')).toBeInTheDocument()
      expect(screen.getByText('parakeet-tdt')).toBeInTheDocument()
      expect(screen.getByText('0.040')).toBeInTheDocument()
      expect(screen.getByText('3.2 s')).toBeInTheDocument()
      expect(screen.getByText('v3')).toBeInTheDocument()
      const links = screen.getAllByRole('link', { name: 'markdown' })
      expect(links[0]).toHaveAttribute('href', `/api/transcripts/${TR1}/markdown`)
      expect(links[1]).toHaveAttribute('href', `/api/transcripts/${TR0}/markdown`)
      expect(screen.getByText('Other versions')).toBeInTheDocument()
      expect(screen.getByText(/small\.en/)).toBeInTheDocument()
      expect(m.count('GET', `/api/transcripts/${TR0}`)).toBe(0)
      const audio = container.querySelector('audio') as HTMLAudioElement
      audio.play = vi.fn(() => Promise.resolve())
      await userEvent.click(screen.getByRole('button', { name: '[01:05]' }))
      expect(audio.currentTime).toBeCloseTo(65.2)
    })

    it('shows running, failed and absent transcripts', async () => {
      const running = detail({ transcripts: [transcriptSummary({ status: 'running' })] })
      mockFetch({
        'GET /api/config': { body: {} },
        [`GET /api/transcripts/${TR1}`]: { body: transcriptDetail({ status: 'running', segments: [] }) },
        [`GET ${path}`]: { body: running },
      })
      renderAt(`/recordings/${ID1}`)
      expect(await screen.findByText('Transcribing…')).toBeInTheDocument()
      expect(screen.queryByRole('link', { name: 'markdown' })).toBeNull()
    })

    it('shows the error code of a failed transcript', async () => {
      mockFetch({
        'GET /api/config': { body: {} },
        [`GET /api/transcripts/${TR1}`]: {
          body: transcriptDetail({ status: 'failed', error_code: 'transcribe_error', segments: [] }),
        },
        [`GET ${path}`]: {
          body: detail({ transcripts: [transcriptSummary({ status: 'failed', error_code: 'transcribe_error' })] }),
        },
      })
      renderAt(`/recordings/${ID1}`)
      expect(await screen.findByText('Transcription failed: transcribe_error')).toBeInTheDocument()
      expect(screen.queryByRole('link', { name: 'markdown' })).toBeNull()
    })

    it('shows the error message of a failed transcribe job next to the code', async () => {
      mockFetch({
        'GET /api/config': { body: {} },
        [`GET /api/transcripts/${TR1}`]: {
          body: transcriptDetail({ status: 'failed', error_code: 'transcribe_error', segments: [] }),
        },
        [`GET ${path}`]: {
          body: detail({
            transcripts: [transcriptSummary({ status: 'failed', error_code: 'transcribe_error' })],
            latest_job: { id: 3, kind: 'transcribe', status: 'failed', attempts: 3, error_code: 'transcribe_error', last_error: 'bad audio', trace_id: null },
          }),
        },
      })
      renderAt(`/recordings/${ID1}`)
      expect(await screen.findByText(/Transcription failed: transcribe_error – bad audio/)).toBeInTheDocument()
    })

    it('shows when the recording was made', async () => {
      mockFetch({
        'GET /api/config': { body: {} },
        [`GET /api/transcripts/${TR1}`]: { body: transcriptDetail() },
        [`GET ${path}`]: { body: detail({ transcripts: [transcriptSummary()], recorded_at: '2026-03-04T10:00:00' }) },
      })
      renderAt(`/recordings/${ID1}`)
      const dt = await screen.findByText('Recorded')
      expect(dt.nextElementSibling).toHaveTextContent(/2026/)
    })

    it('seeks the audio element when a segment timestamp is clicked', async () => {
      mockFetch({
        'GET /api/config': { body: {} },
        [`GET /api/transcripts/${TR1}`]: { body: transcriptDetail() },
        [`GET ${path}`]: { body: detail({ transcripts: [transcriptSummary()] }) },
      })
      const { container } = renderAt(`/recordings/${ID1}`)
      await screen.findByText('second line')
      const audio = container.querySelector('audio') as HTMLAudioElement
      audio.play = vi.fn(() => Promise.resolve())
      await userEvent.click(screen.getByRole('button', { name: '[01:05]' }))
      expect(audio.currentTime).toBeCloseTo(65.2)
      expect(audio.play).toHaveBeenCalled()
    })

    it('says so when a done transcript has no segments or none exists', async () => {
      mockFetch({
        'GET /api/config': { body: {} },
        [`GET /api/transcripts/${TR1}`]: { body: transcriptDetail({ segments: [] }) },
        [`GET ${path}`]: { body: detail({ transcripts: [transcriptSummary()] }) },
      })
      renderAt(`/recordings/${ID1}`)
      expect(await screen.findByText('No segments available.')).toBeInTheDocument()
    })

    it('shows an empty state without transcripts', async () => {
      mockFetch({ 'GET /api/config': { body: {} }, [`GET ${path}`]: { body: detail() } })
      renderAt(`/recordings/${ID1}`)
      expect(await screen.findByText('No transcript yet.')).toBeInTheDocument()
    })

    it('prefers the done transcript over a newer failed one', async () => {
      const m = mockFetch({
        'GET /api/config': { body: {} },
        [`GET /api/transcripts/${TR0}`]: { body: transcriptDetail({ id: TR0, version: 1 }) },
        [`GET ${path}`]: {
          body: detail({
            transcripts: [transcriptSummary({ status: 'failed' }), transcriptSummary({ id: TR0, version: 1 })],
          }),
        },
      })
      renderAt(`/recordings/${ID1}`)
      expect(await screen.findByText('hello there')).toBeInTheDocument()
      expect(m.count('GET', `/api/transcripts/${TR1}`)).toBe(0)
      // the failed attempt stays listed under "Other versions", without a link to a file it never wrote
      expect(screen.getByTestId('chip-failed')).toBeInTheDocument()
      const links = screen.getAllByRole('link', { name: 'markdown' })
      expect(links).toHaveLength(1)
      expect(links[0]).toHaveAttribute('href', `/api/transcripts/${TR0}/markdown`)
    })

    it('polls while a transcript is running', async () => {
      const m = mockFetch({
        'GET /api/config': { body: { UI_POLL_S: 0.05 } },
        [`GET /api/transcripts/${TR1}`]: { body: transcriptDetail({ status: 'running', segments: [] }) },
        [`GET ${path}`]: { body: detail({ transcripts: [transcriptSummary({ status: 'running' })] }) },
      })
      renderAt(`/recordings/${ID1}`)
      await waitFor(() => expect(m.count('GET', path)).toBeGreaterThan(1))
    })
  })
})
