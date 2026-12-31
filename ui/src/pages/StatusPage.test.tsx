// SPDX-License-Identifier: AGPL-3.0-or-later
import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ID2, failedRecording, health, recording, stats, worker } from '../test/fixtures'
import { mockFetch } from '../test/mockFetch'
import type { MockReply } from '../test/mockFetch'
import { renderAt } from '../test/render'

afterEach(() => vi.unstubAllGlobals())

function setup(items = [recording(), failedRecording()], config: Record<string, unknown> = {}, extra = {}) {
  return mockFetch({
    'GET /api/config': { body: config },
    'GET /api/stats': { body: stats() },
    'GET /api/recordings': { body: { items, total: items.length } },
    ...extra,
  })
}

describe('StatusPage', () => {
  it('shows count cards from stats', async () => {
    setup()
    renderAt('/')
    const card = async (n: string) => (await screen.findByTestId(`count-${n}`)).textContent
    await waitFor(async () => expect(await card('transcribed')).toContain('4'))
    expect(await card('tagging')).toContain('0')
    expect(await card('archive pending')).toContain('9')
    // 2 failed pipeline stages + 1 failed transfer state
    expect(await card('failed')).toContain('3')
    expect(await card('discarded')).toContain('7')
    expect(screen.getByText('llm_error: 2')).toBeInTheDocument()
  })

  it('shows the tagging cards in the D15 order with their stats', async () => {
    setup()
    renderAt('/')
    await waitFor(async () => expect((await screen.findByTestId('count-tagged')).textContent).toContain('5'))
    const labels = screen.getAllByTestId(/^count-/).map((c) => c.getAttribute('data-testid'))
    expect(labels).toEqual([
      'count-transferred', 'count-archive pending', 'count-transcribed', 'count-tagging',
      'count-tagged', 'count-reviewed', 'count-discarded', 'count-failed',
    ])
    expect(screen.getByTestId('count-tagged')).toHaveTextContent('5')
    expect(screen.getByTestId('count-reviewed')).toHaveTextContent('6')
    expect(screen.getByTestId('count-discarded')).toHaveTextContent('7')
  })

  it('renders chips, error tooltip and links', async () => {
    setup()
    renderAt('/')
    const rows = await screen.findAllByTestId('recording-row')
    expect(rows).toHaveLength(2)
    expect(within(rows[0]).getByTestId('chip-archived')).toBeInTheDocument()
    expect(within(rows[0]).getByTestId('chip-transferred')).toBeInTheDocument()
    expect(within(rows[0]).getByRole('link', { name: 'audio' })).toHaveAttribute('href', expect.stringContaining('/audio'))
    expect(within(rows[0]).getByRole('link', { name: 'detail' })).toBeInTheDocument()
    expect(within(rows[1]).getByTestId('chip-failed')).toHaveAttribute('title', 'llm_error: boom')
    expect(within(rows[1]).getByRole('button', { name: 'Retry' })).toBeInTheDocument()
    expect(within(rows[0]).queryByRole('button', { name: 'Retry' })).toBeNull()
  })

  it('labels tagged stages and links review/transcript when present', async () => {
    const tagged = recording({ pipeline_stage: 'tagged', pending_suggestion_id: ID2, done_transcript_id: ID2 })
    const re = recording({
      id: ID2,
      pipeline_stage: 'tagged',
      assignment: { category_id: ID2, category_name: 'Journal', category_version: 1, assigned_at: null },
    })
    setup([tagged, re])
    renderAt('/')
    expect(await screen.findByText('tagged – awaiting review')).toBeInTheDocument()
    expect(screen.getByText('tagged – re-review pending (currently Journal)')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'review' })).toBeInTheDocument()
  })

  it('archive pending row shows text and no Retry for the archive itself', async () => {
    setup([recording({ transfer_state: 'archive_pending', pipeline_stage: 'transferred', latest_job: null })])
    renderAt('/')
    expect(await screen.findByText('archive pending – reconnect the recorder')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
  })

  it('archive pending row with a failed job still offers Retry for that job', async () => {
    setup([
      recording({ transfer_state: 'archive_pending', pipeline_stage: 'failed', latest_job: failedRecording().latest_job }),
    ])
    renderAt('/')
    expect(await screen.findByText('archive pending – reconnect the recorder')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('filtering to failed requests stage=failed and resets to page 1', async () => {
    const m = setup()
    renderAt('/')
    await screen.findAllByTestId('recording-row')
    await userEvent.selectOptions(screen.getByLabelText('Stage'), 'failed')
    await waitFor(() => expect(m.calls.some((c) => c.path === '/api/recordings' && c.search.get('stage') === 'failed')).toBe(true))
    await userEvent.type(screen.getByLabelText('Search'), 'abc')
    await userEvent.selectOptions(screen.getByLabelText('Transfer state'), 'archived')
    await userEvent.type(screen.getByLabelText('Error code'), 'llm_error')
    await userEvent.type(screen.getByLabelText('Folder'), 'F')
    await waitFor(() =>
      expect(
        m.calls.some((c) => c.search.get('q') === 'abc' && c.search.get('transfer_state') === 'archived' && c.search.get('error_code') === 'llm_error' && c.search.get('folder') === 'F'),
      ).toBe(true),
    )
  })

  it('Retry posts the latest job kind and refetches', async () => {
    const m = setup(undefined, {}, { [`POST /api/recordings/${ID2}/retry`]: { body: {} } })
    renderAt('/')
    const before = (await screen.findAllByTestId('recording-row')) && m.count('GET', '/api/recordings')
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(m.count('POST', `/api/recordings/${ID2}/retry`)).toBe(1))
    expect(m.calls.find((c) => c.method === 'POST')?.body).toEqual({ stage: 'tag' })
    await waitFor(() => expect(m.count('GET', '/api/recordings')).toBeGreaterThan(before))
  })

  it('409 on Retry shows the refreshed notice', async () => {
    const conflict: MockReply = { status: 409, body: { code: 'stale_status', message: 'no failed tag job', field: null } }
    setup(undefined, {}, { [`POST /api/recordings/${ID2}/retry`]: conflict })
    renderAt('/')
    await userEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('state changed, refreshed')).toBeInTheDocument()
  })

  it('shows trace link only when JAEGER_URL is set', async () => {
    setup(undefined, { JAEGER_URL: 'http://jaeger:16686' })
    const { unmount } = renderAt('/')
    const links = await screen.findAllByRole('link', { name: 'trace' })
    expect(links[0]).toHaveAttribute('href', 'http://jaeger:16686/trace/abc123')
    unmount()
    setup()
    renderAt('/')
    await screen.findAllByTestId('recording-row')
    expect(screen.queryByRole('link', { name: 'trace' })).toBeNull()
  })

  it('paginates', async () => {
    const m = mockFetch({
      'GET /api/config': { body: {} },
      'GET /api/stats': { body: stats() },
      'GET /api/recordings': { body: { items: [recording()], total: 120 } },
    })
    renderAt('/')
    expect(await screen.findByText('1–50 of 120')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Next' }))
    expect(await screen.findByText('51–100 of 120')).toBeInTheDocument()
    expect(m.calls.some((c) => c.search.get('offset') === '50')).toBe(true)
    await userEvent.click(screen.getByRole('button', { name: 'Previous' }))
    expect(await screen.findByText('1–50 of 120')).toBeInTheDocument()
  })

  it('shows API errors', async () => {
    mockFetch({
      'GET /api/config': { body: {} },
      'GET /api/stats': { body: stats() },
      'GET /api/recordings': { status: 500, body: { code: 'db_error', message: 'down', field: null } },
    })
    renderAt('/')
    expect(await screen.findByRole('alert')).toHaveTextContent('db_error: down')
  })

  it('shows a failed transcribe job with its error code and retries it', async () => {
    const failed = failedRecording({
      error_code: 'transcribe_error',
      error_message: 'bad audio',
      latest_job: {
        id: 9, kind: 'transcribe', status: 'failed', attempts: 3,
        error_code: 'transcribe_error', last_error: 'bad audio', trace_id: null,
      },
    })
    const m = setup([failed], {}, { [`POST /api/recordings/${ID2}/retry`]: { body: {} } })
    renderAt('/')
    const row = await screen.findByTestId('recording-row')
    expect(within(row).getByTestId('chip-failed')).toHaveAttribute('title', 'transcribe_error: bad audio')
    await userEvent.click(within(row).getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(m.count('POST', `/api/recordings/${ID2}/retry`)).toBe(1))
    expect(m.calls.find((c) => c.method === 'POST')?.body).toEqual({ stage: 'transcribe' })
  })

  it('shows transcribing and transcribed chips and links the markdown', async () => {
    const running = recording({ pipeline_stage: 'transcribing' })
    const done = recording({ id: ID2, pipeline_stage: 'transcribed', done_transcript_id: ID2 })
    setup([running, done])
    renderAt('/')
    const rows = await screen.findAllByTestId('recording-row')
    expect(within(rows[0]).getByTestId('chip-transcribing')).toBeInTheDocument()
    expect(within(rows[1]).getByTestId('chip-transcribed')).toBeInTheDocument()
    expect(within(rows[1]).getByRole('link', { name: 'transcript' })).toHaveAttribute(
      'href',
      `/api/transcripts/${ID2}/markdown`,
    )
  })

  it('shows diagnostics for deferred transcribe jobs that remain queued', async () => {
    const deferred = recording({
      pipeline_stage: 'transcribing',
      error_code: null,
      error_message: null,
      latest_job: {
        id: 8,
        kind: 'transcribe',
        status: 'queued',
        attempts: 0,
        error_code: 'model_download_failed',
        last_error: 'model unavailable',
        trace_id: null,
      },
    })
    setup([deferred])
    renderAt('/')
    const row = await screen.findByTestId('recording-row')
    expect(within(row).getByTestId('chip-transcribing')).toHaveAttribute(
      'title',
      'model_download_failed: model unavailable',
    )
    expect(within(row).getByText('model_download_failed')).toBeInTheDocument()
  })

  describe('worker banner', () => {
    const NOT_RUNNING = 'worker not running: new recordings wait in the queue'
    const poll = { UI_POLL_S: 0.05 }
    const active = { 'GET /api/stats': { body: stats({ active_jobs: 1 }) } }

    it('shows no banner when the worker is ok and ready', async () => {
      const m = setup(undefined, poll, { ...active, 'GET /api/health': { body: health() } })
      renderAt('/')
      await screen.findAllByTestId('recording-row')
      await waitFor(() => expect(m.count('GET', '/api/health')).toBeGreaterThan(1))
      expect(screen.queryByTestId('worker-banner')).toBeNull()
    })

    it.each([
      ['stale', worker({ state: 'stale', stt_state: 'ready' }), [NOT_RUNNING]],
      ['never_seen', worker({ state: 'never_seen', last_seen_at: null, stt_state: null }), [NOT_RUNNING]],
      ['model_missing', worker({ stt_state: 'model_missing' }), ['worker cannot transcribe: model_missing']],
      ['starting', worker({ stt_state: 'starting' }), ['worker cannot transcribe: starting']],
      [
        'stale and model_missing',
        worker({ state: 'stale', stt_state: 'model_missing' }),
        [NOT_RUNNING, 'worker cannot transcribe: model_missing'],
      ],
    ])('shows the banner for %s', async (_name, w, lines) => {
      setup(undefined, {}, { 'GET /api/health': { body: health(w) } })
      renderAt('/')
      const banner = await screen.findByTestId('worker-banner')
      expect(banner).toHaveAttribute('role', 'status')
      expect(screen.getByRole('status')).toBe(banner)
      expect(within(banner).getAllByText(/^worker /).map((e) => e.textContent)).toEqual(lines)
    })

    it('shows no banner when health has no worker (database down)', async () => {
      const m = setup(undefined, {}, { 'GET /api/health': { status: 503, body: health(null) } })
      renderAt('/')
      await screen.findAllByTestId('recording-row')
      await waitFor(() => expect(m.count('GET', '/api/health')).toBeGreaterThan(0))
      expect(screen.queryByTestId('worker-banner')).toBeNull()
    })

    it('clears on the next poll after recovery and returns when the worker stops again', async () => {
      let current = worker({ state: 'stale' })
      setup(undefined, poll, { ...active, 'GET /api/health': () => ({ body: health(current) }) })
      renderAt('/')
      expect(await screen.findByText(NOT_RUNNING)).toBeInTheDocument()
      current = worker()
      await waitFor(() => expect(screen.queryByTestId('worker-banner')).toBeNull())
      current = worker({ stt_state: 'model_missing' })
      expect(await screen.findByText('worker cannot transcribe: model_missing')).toBeInTheDocument()
    })
  })
})
