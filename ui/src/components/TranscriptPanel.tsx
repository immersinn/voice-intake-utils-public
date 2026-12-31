// SPDX-License-Identifier: AGPL-3.0-or-later
import { useTranscript } from '../api/hooks'
import type { TranscriptSummary } from '../api/client'
import { Chip } from './Chip'
import { ErrorBanner } from './ErrorBanner'
import { TraceLink } from './TraceLink'
import { formatDate, formatDuration, formatTimestamp } from './format'

/** The transcript to show: the `done` one, else the newest (the API lists newest first). */
function currentTranscript(list: TranscriptSummary[]): TranscriptSummary | undefined {
  return list.find((t) => t.status === 'done') ?? list[0]
}

/** Only `done` and imported `superseded` transcripts have a `.md`; a running or failed one would link to a 404. */
function hasMarkdown(status: string): boolean {
  return status === 'done' || status === 'superseded'
}

function Facts({ facts }: { facts: [string, React.ReactNode][] }) {
  return (
    <dl className="mt-2 grid grid-cols-[10rem_1fr] gap-y-1 text-sm">
      {facts.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-slate-500">{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  )
}

export function TranscriptPanel({
  transcripts,
  recordedAt,
  latestJob,
  onSeek,
}: {
  transcripts: TranscriptSummary[]
  recordedAt?: string | null
  /** The recording's latest job; its `last_error` is the message for a failed transcribe job. */
  latestJob?: { kind: string; last_error: string | null } | null
  onSeek?: (seconds: number) => void
}) {
  const current = currentTranscript(transcripts)
  const detail = useTranscript(current?.id, current?.status)
  if (!current) return <p className="text-sm text-slate-500">No transcript yet.</p>
  const older = transcripts.filter((t) => t.id !== current.id)
  const t = detail.data
  const failMessage = latestJob?.kind === 'transcribe' ? latestJob.last_error : null
  return (
    <div>
      <div className="flex items-center gap-2 text-sm">
        <Chip value={current.status} />
        <span>v{current.version}</span>
        {hasMarkdown(current.status) && (
          <a className="text-blue-700 underline" href={`/api/transcripts/${current.id}/markdown`}>
            markdown
          </a>
        )}
        <TraceLink traceId={t?.trace_id} />
      </div>
      {current.status === 'running' && <p className="mt-2 text-sm text-slate-600">Transcribing…</p>}
      {current.status === 'failed' && (
        <p role="alert" className="mt-2 text-sm text-red-700">
          Transcription failed{current.error_code ? `: ${current.error_code}` : ''}
          {failMessage ? ` – ${failMessage}` : ''}
        </p>
      )}
      <ErrorBanner error={detail.error} />
      {t && (
        <>
          <Facts
            facts={[
              ['Engine', t.engine ?? '–'],
              ['Model', t.model_name ?? '–'],
              ['Model version', t.model_version ?? '–'],
              ['Language', t.language ?? '–'],
              ['Duration', formatDuration(t.duration_s)],
              ['RTF', t.rtf == null ? '–' : t.rtf.toFixed(3)],
              ['Processing time', t.processing_s == null ? '–' : `${t.processing_s.toFixed(1)} s`],
              ['Recorded', recordedAt ? formatDate(recordedAt) : '–'],
              ['Created', formatDate(t.created_at)],
            ]}
          />
          {t.status === 'done' &&
            (t.segments.length === 0 ? (
              <p className="mt-2 text-sm text-slate-500">No segments available.</p>
            ) : (
              <ol className="mt-3 space-y-1 text-sm" aria-label="Segments">
                {t.segments.map((seg, i) => (
                  <li key={i}>
                    {onSeek ? (
                      <button
                        type="button"
                        className="mr-2 font-mono text-blue-700 underline"
                        onClick={() => onSeek(seg.start)}
                      >
                        {formatTimestamp(seg.start)}
                      </button>
                    ) : (
                      <span className="mr-2 font-mono text-slate-500">{formatTimestamp(seg.start)}</span>
                    )}
                    {seg.text}
                  </li>
                ))}
              </ol>
            ))}
        </>
      )}
      {older.length > 0 && (
        <div className="mt-3">
          <h3 className="text-sm font-medium text-slate-600">Other versions</h3>
          <ul className="text-sm">
            {older.map((o) => (
              <li key={o.id}>
                v{o.version} <Chip value={o.status} /> {o.engine ?? ''} {o.model_name ?? ''} {formatDate(o.created_at)}{' '}
                {hasMarkdown(o.status) && (
                  <a className="text-blue-700 underline" href={`/api/transcripts/${o.id}/markdown`}>
                    markdown
                  </a>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  )
}
