// SPDX-License-Identifier: AGPL-3.0-or-later
import { Link } from '@tanstack/react-router'
import { useState } from 'react'
import { isConflict } from '../api/client'
import type { PipelineStage, RecordingRow, Stats, TransferState } from '../api/client'
import { useConfig, useRecordings, useRetry, useStats } from '../api/hooks'
import { WorkerBanner } from '../components/WorkerBanner'
import { Chip } from '../components/Chip'
import { CountCard } from '../components/CountCard'
import { ErrorBanner, Notice } from '../components/ErrorBanner'
import { TraceLink } from '../components/TraceLink'
import { formatDate } from '../components/format'
import { stageLabel, stageTimestamp } from '../components/stage'

const PAGE_SIZE = 50
const STAGES: PipelineStage[] = [
  'transferred', 'transcribing', 'transcribed', 'tagging', 'tagged', 'reviewed', 'discarded', 'failed',
]
const TRANSFER_STATES: TransferState[] = ['transferring', 'archived', 'archive_pending', 'not_on_recorder', 'failed']
const CARDS: { label: string; source: 'stage' | 'state' | 'both'; key: string }[] = [
  { label: 'transferred', source: 'stage', key: 'transferred' },
  { label: 'archive pending', source: 'state', key: 'archive_pending' },
  { label: 'transcribed', source: 'stage', key: 'transcribed' },
  { label: 'tagging', source: 'stage', key: 'tagging' },
  { label: 'tagged', source: 'stage', key: 'tagged' },
  { label: 'reviewed', source: 'stage', key: 'reviewed' },
  { label: 'discarded', source: 'stage', key: 'discarded' },
  // A copy failure is a transfer-state failure and a failed job is a stage failure; the card counts both.
  { label: 'failed', source: 'both', key: 'failed' },
]

function cardValue(source: 'stage' | 'state' | 'both', key: string, s?: Stats): number | undefined {
  if (!s) return undefined
  if (source === 'stage') return s.pipeline_stages[key]
  if (source === 'state') return s.transfer_states[key]
  return (s.pipeline_stages[key] ?? 0) + (s.transfer_states[key] ?? 0)
}

function Dash() {
  return <span className="text-slate-400">–</span>
}

function Row({ r, onRetry, pending }: { r: RecordingRow; onRetry: (r: RecordingRow) => void; pending: boolean }) {
  const jaeger = useConfig().data?.JAEGER_URL
  const errorCode =
    (r.latest_job?.status === 'queued' ? r.latest_job.error_code : null) ?? r.error_code ?? r.latest_job?.error_code
  const errorMessage =
    (r.latest_job?.status === 'queued' && r.latest_job.error_code ? r.latest_job.last_error : null) ??
    r.error_message ??
    r.latest_job?.last_error
  const err = errorCode ? `${errorCode}: ${errorMessage ?? ''}` : undefined
  const ts = stageTimestamp(r)
  return (
    <tr className="border-t border-slate-200 align-top" data-testid="recording-row">
      <td className="px-2 py-2 whitespace-nowrap">{formatDate(r.recorded_at ?? r.pulled_at)}</td>
      <td className="px-2 py-2">{r.source_folder ?? <Dash />}</td>
      <td className="px-2 py-2">
        <Chip value={r.transfer_state} />
      </td>
      <td className="px-2 py-2">
        <Chip value={r.pipeline_stage} label={stageLabel(r)} title={err} />
        {ts && <div className="text-xs text-slate-500">{formatDate(ts)}</div>}
        {err && (
          <div className="text-xs text-red-700" title={err}>
            {errorCode}
          </div>
        )}
        {r.transfer_state === 'archive_pending' && (
          <div className="text-xs text-amber-700">archive pending – reconnect the recorder</div>
        )}
      </td>
      <td className="px-2 py-2 space-x-2 whitespace-nowrap">
        <a className="text-blue-700 underline" href={`/api/recordings/${r.id}/audio`}>
          audio
        </a>
        {r.done_transcript_id ? (
          <a className="text-blue-700 underline" href={`/api/transcripts/${r.done_transcript_id}/markdown`}>
            transcript
          </a>
        ) : (
          <Dash />
        )}
        {r.pending_suggestion_id ? <Link to="/review" className="text-blue-700 underline">review</Link> : <Dash />}
        <Link to="/recordings/$id" params={{ id: r.id }} className="text-blue-700 underline">
          detail
        </Link>
        {typeof jaeger === 'string' && jaeger && <TraceLink traceId={r.trace_id} />}
      </td>
      <td className="px-2 py-2">
        {r.pipeline_stage === 'failed' && r.latest_job && (
          <button
            type="button"
            disabled={pending}
            onClick={() => onRetry(r)}
            className="rounded border border-slate-300 bg-white px-2 py-1 text-sm hover:bg-slate-100 disabled:opacity-50"
          >
            Retry
          </button>
        )}
      </td>
    </tr>
  )
}

export function StatusPage() {
  const [stage, setStage] = useState<PipelineStage | ''>('')
  const [transferState, setTransferState] = useState<TransferState | ''>('')
  const [errorCode, setErrorCode] = useState('')
  const [folder, setFolder] = useState('')
  const [q, setQ] = useState('')
  const [offset, setOffset] = useState(0)
  const stats = useStats()
  const recordings = useRecordings({
    stage,
    transfer_state: transferState,
    error_code: errorCode,
    folder,
    q,
    limit: PAGE_SIZE,
    offset,
  })
  const retry = useRetry()

  const filter = <T,>(set: (v: T) => void) => (v: T) => {
    set(v)
    setOffset(0)
  }
  const total = recordings.data?.total ?? 0
  const codes = Object.entries(stats.data?.error_codes ?? {})

  return (
    <section>
      <div className="flex items-baseline justify-between">
        <h1 className="text-2xl font-semibold">Status</h1>
        <Link to="/transfers" className="text-blue-700 underline">
          Transfer runs
        </Link>
      </div>
      <ErrorBanner error={stats.error} />
      <WorkerBanner />
      <div className="mt-4 grid grid-cols-2 gap-3 md:grid-cols-4 lg:grid-cols-8">
        {CARDS.map((c) => (
          <CountCard
            key={c.label}
            label={c.label}
            value={cardValue(c.source, c.key, stats.data)}
          />
        ))}
      </div>
      <div className="mt-4">
        <h2 className="font-semibold">Failures by error code</h2>
        {codes.length === 0 ? (
          <p className="text-sm text-slate-500">No failures.</p>
        ) : (
          <ul className="text-sm">
            {codes.map(([code, n]) => (
              <li key={code}>
                {code}: {n}
              </li>
            ))}
          </ul>
        )}
      </div>

      <form className="mt-4 flex flex-wrap items-end gap-3" onSubmit={(e) => e.preventDefault()}>
        <label className="text-sm">
          Stage
          <select
            className="ml-1 rounded border border-slate-300 bg-white p-1"
            value={stage}
            onChange={(e) => filter(setStage)(e.target.value as PipelineStage | '')}
          >
            <option value="">all</option>
            {STAGES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm">
          Transfer state
          <select
            className="ml-1 rounded border border-slate-300 bg-white p-1"
            value={transferState}
            onChange={(e) => filter(setTransferState)(e.target.value as TransferState | '')}
          >
            <option value="">all</option>
            {TRANSFER_STATES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm">
          Error code
          <input
            list="error-codes"
            className="ml-1 rounded border border-slate-300 bg-white p-1"
            value={errorCode}
            onChange={(e) => filter(setErrorCode)(e.target.value)}
          />
          <datalist id="error-codes">
            {codes.map(([code]) => (
              <option key={code} value={code} />
            ))}
          </datalist>
        </label>
        <label className="text-sm">
          Folder
          <input
            className="ml-1 rounded border border-slate-300 bg-white p-1"
            value={folder}
            onChange={(e) => filter(setFolder)(e.target.value)}
          />
        </label>
        <label className="text-sm">
          Search
          <input
            type="search"
            className="ml-1 rounded border border-slate-300 bg-white p-1"
            value={q}
            onChange={(e) => filter(setQ)(e.target.value)}
          />
        </label>
      </form>

      <ErrorBanner error={recordings.error} />
      {retry.isError &&
        (isConflict(retry.error) ? <Notice>state changed, refreshed</Notice> : <ErrorBanner error={retry.error} />)}

      <table className="mt-4 w-full bg-white text-left text-sm">
        <thead className="text-xs uppercase text-slate-500">
          <tr>
            <th className="px-2 py-1">Date</th>
            <th className="px-2 py-1">Folder</th>
            <th className="px-2 py-1">Transfer</th>
            <th className="px-2 py-1">Stage</th>
            <th className="px-2 py-1">Links</th>
            <th className="px-2 py-1" />
          </tr>
        </thead>
        <tbody>
          {recordings.isPending && (
            <tr>
              <td colSpan={6} className="px-2 py-3 text-slate-500">
                Loading…
              </td>
            </tr>
          )}
          {recordings.data?.items.length === 0 && (
            <tr>
              <td colSpan={6} className="px-2 py-3 text-slate-500">
                No recordings match.
              </td>
            </tr>
          )}
          {recordings.data?.items.map((r) => (
            <Row
              key={r.id}
              r={r}
              pending={retry.isPending}
              onRetry={(row) =>
                row.latest_job && retry.mutate({ id: row.id, stage: row.latest_job.kind as 'transcribe' | 'tag' })
              }
            />
          ))}
        </tbody>
      </table>

      <div className="mt-3 flex items-center gap-3 text-sm">
        <button
          type="button"
          disabled={offset === 0}
          onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
          className="rounded border border-slate-300 bg-white px-2 py-1 disabled:opacity-50"
        >
          Previous
        </button>
        <span>
          {total === 0 ? 0 : offset + 1}–{Math.min(offset + PAGE_SIZE, total)} of {total}
        </span>
        <button
          type="button"
          disabled={offset + PAGE_SIZE >= total}
          onClick={() => setOffset(offset + PAGE_SIZE)}
          className="rounded border border-slate-300 bg-white px-2 py-1 disabled:opacity-50"
        >
          Next
        </button>
      </div>
    </section>
  )
}
