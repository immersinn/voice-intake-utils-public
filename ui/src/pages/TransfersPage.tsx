// SPDX-License-Identifier: AGPL-3.0-or-later
import { Link } from '@tanstack/react-router'
import { useState } from 'react'
import type { TransferRunRow } from '../api/client'
import { useTransfer, useTransfers } from '../api/hooks'
import { Chip } from '../components/Chip'
import { ErrorBanner } from '../components/ErrorBanner'
import { TraceLink } from '../components/TraceLink'
import { formatDate } from '../components/format'

export const TRANSFER_COMMAND =
  'docker compose -f deploy/compose.yaml --env-file .env run --rm cli vi transfer --device "/run/media/<user>/IC RECORDER"'

function RunItems({ id }: { id: string }) {
  const run = useTransfer(id)
  if (run.isPending) return <p className="text-slate-500">Loading items…</p>
  if (run.isError) return <ErrorBanner error={run.error} />
  if (run.data.items.length === 0) return <p className="text-slate-500">No files in this run.</p>
  return (
    <table className="w-full text-left text-xs">
      <thead className="text-slate-500">
        <tr>
          <th className="px-2 py-1">Device path</th>
          <th className="px-2 py-1">Copy</th>
          <th className="px-2 py-1">Archive</th>
          <th className="px-2 py-1">Archive path</th>
          <th className="px-2 py-1">Error</th>
          <th className="px-2 py-1">Recording</th>
        </tr>
      </thead>
      <tbody>
        {run.data.items.map((i) => (
          <tr key={i.id} className="border-t border-slate-200">
            <td className="px-2 py-1">{i.device_path}</td>
            <td className="px-2 py-1">
              <Chip value={i.copy_outcome} />
            </td>
            <td className="px-2 py-1">
              <Chip value={i.archive_outcome} />
            </td>
            <td className="px-2 py-1">{i.archive_path ?? '–'}</td>
            <td className="px-2 py-1">{i.error_code ? `${i.error_code}: ${i.error_message ?? ''}` : '–'}</td>
            <td className="px-2 py-1">
              {i.recording_id ? (
                <Link to="/recordings/$id" params={{ id: i.recording_id }} className="text-blue-700 underline">
                  {i.recording_original_name ?? i.recording_id}
                </Link>
              ) : (
                '–'
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function RunRow({ run }: { run: TransferRunRow }) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <tr
        className="cursor-pointer border-t border-slate-200 hover:bg-slate-50"
        data-testid="run-row"
        onClick={() => setOpen(!open)}
      >
        <td className="px-2 py-2" onClick={(e) => e.stopPropagation()}>
          <button
            type="button"
            aria-expanded={open}
            aria-label={`Show files for run ${run.id}`}
            onClick={() => setOpen(!open)}
            className="rounded border border-slate-300 px-1 text-xs hover:bg-slate-100"
          >
            {open ? '▾' : '▸'}
          </button>
        </td>
        <td className="px-2 py-2">{formatDate(run.started_at)}</td>
        <td className="px-2 py-2">{formatDate(run.ended_at)}</td>
        <td className="px-2 py-2">{run.trigger}</td>
        <td className="px-2 py-2">{run.device_label}</td>
        <td className="px-2 py-2">
          found {run.discovered}, copied {run.copied}, duplicates {run.duplicates}, failed {run.failed}, archived{' '}
          {run.archived}, archive failed {run.archive_failed}
        </td>
        <td className="px-2 py-2">
          <Chip value={run.status} />
        </td>
        <td className="px-2 py-2" onClick={(e) => e.stopPropagation()}>
          <TraceLink traceId={run.trace_id} />
        </td>
      </tr>
      {open && (
        <tr>
          <td colSpan={8} className="bg-slate-50 px-4 py-2">
            <RunItems id={run.id} />
          </td>
        </tr>
      )}
    </>
  )
}

export function TransfersPage() {
  const runs = useTransfers()
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const copy = async () => {
    try {
      if (!navigator.clipboard) throw new Error('no clipboard')
      await navigator.clipboard.writeText(TRANSFER_COMMAND)
      setCopyState('copied')
    } catch {
      setCopyState('failed')
    }
  }
  return (
    <section>
      <h1 className="text-2xl font-semibold">Transfers</h1>
      <div className="mt-3 rounded border border-slate-200 bg-white p-3">
        <p className="text-sm text-slate-600">
          Plug in the recorder and the transfer starts on its own. To run it by hand:
        </p>
        <pre className="mt-2 select-all overflow-x-auto rounded bg-slate-900 p-2 text-xs text-slate-100">
          <code>{TRANSFER_COMMAND}</code>
        </pre>
        <button
          type="button"
          className="mt-2 rounded border border-slate-300 px-2 py-1 text-sm hover:bg-slate-100"
          onClick={() => void copy()}
        >
          {copyState === 'copied' ? 'Copied' : 'Copy command'}
        </button>
        {copyState === 'failed' && (
          <p role="status" className="mt-1 text-sm text-red-700">
            Copy failed. Select the command above and copy it manually.
          </p>
        )}
      </div>
      <ErrorBanner error={runs.error} />
      <table className="mt-4 w-full bg-white text-left text-sm">
        <thead className="text-xs uppercase text-slate-500">
          <tr>
            <th className="px-2 py-1">
              <span className="sr-only">Files</span>
            </th>
            <th className="px-2 py-1">Started</th>
            <th className="px-2 py-1">Ended</th>
            <th className="px-2 py-1">Trigger</th>
            <th className="px-2 py-1">Device</th>
            <th className="px-2 py-1">Counts</th>
            <th className="px-2 py-1">Status</th>
            <th className="px-2 py-1">Trace</th>
          </tr>
        </thead>
        <tbody>
          {runs.isPending && (
            <tr>
              <td colSpan={8} className="px-2 py-3 text-slate-500">
                Loading…
              </td>
            </tr>
          )}
          {runs.data?.items.length === 0 && (
            <tr>
              <td colSpan={8} className="px-2 py-3 text-slate-500">
                No transfer runs yet.
              </td>
            </tr>
          )}
          {runs.data?.items.map((r) => <RunRow key={r.id} run={r} />)}
        </tbody>
      </table>
    </section>
  )
}
