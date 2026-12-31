// SPDX-License-Identifier: AGPL-3.0-or-later
import { Link } from '@tanstack/react-router'
import { useRef } from 'react'
import { ApiError, isConflict } from '../api/client'
import type { RecordingDetail } from '../api/client'
import { useRecording, useUndiscard } from '../api/hooks'
import { Chip } from '../components/Chip'
import { ErrorBanner, Notice } from '../components/ErrorBanner'
import { TranscriptPanel } from '../components/TranscriptPanel'
import { TraceLink } from '../components/TraceLink'
import { formatBytes, formatDate, formatDuration } from '../components/format'

function Section({ title, empty, children }: { title: string; empty?: string; children?: React.ReactNode }) {
  return (
    <section className="mt-6" aria-label={title}>
      <h2 className="font-semibold">{title}</h2>
      {empty ? <p className="text-sm text-slate-500">{empty}</p> : children}
    </section>
  )
}

type Suggestion = RecordingDetail['suggestions'][number]
type Review = RecordingDetail['reviews'][number]

const TH = 'px-2 py-1'
const TD = 'px-2 py-1 align-top'

function categoryLabel(name: string | null | undefined, version: number | null | undefined): string {
  return name ? `${name}${version == null ? '' : ` (v${version})`}` : '–'
}

/** The recording's suggestions, newest first; a pending one links to the review queue. */
function SuggestionsTable({ suggestions }: { suggestions: Suggestion[] }) {
  if (suggestions.length === 0) return null
  return (
    <table aria-label="Suggestions" className="mt-1 w-full text-left text-sm">
      <thead className="text-xs uppercase text-slate-500">
        <tr>
          <th className={TH}>Created</th>
          <th className={TH}>Bucket</th>
          <th className={TH}>Best category</th>
          <th className={TH}>Confidence</th>
          <th className={TH}>Status</th>
          <th className={TH}>Proposal</th>
          <th className={TH} />
        </tr>
      </thead>
      <tbody>
        {suggestions.map((s) => (
          <tr key={s.id} data-testid="suggestion-row" className="border-t border-slate-200">
            <td className={`${TD} whitespace-nowrap`}>{formatDate(s.created_at)}</td>
            <td className={TD}>{s.bucket ?? '–'}</td>
            <td className={TD}>{categoryLabel(s.best_category_name, s.best_category_version)}</td>
            <td className={TD}>{s.confidence == null ? '–' : `${Math.round(s.confidence * 100)}%`}</td>
            <td className={TD}>
              <Chip value={s.status} />
            </td>
            <td className={TD}>
              {s.proposed_category ? (
                <>
                  <span className="font-medium">
                    {s.proposed_category.name} ({s.proposed_category.kind})
                  </span>
                  <div className="text-xs text-slate-600">{s.proposed_category.description}</div>
                  <div className="text-xs text-slate-500">{s.proposed_category.rationale}</div>
                </>
              ) : (
                '–'
              )}
            </td>
            <td className={TD}>
              {s.status === 'pending' && (
                <Link to="/review" className="text-blue-700 underline">
                  review
                </Link>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

/** The recording's review history, newest first. A discard has no category. */
function ReviewsTable({ reviews }: { reviews: Review[] }) {
  if (reviews.length === 0) return null
  return (
    <table aria-label="Reviews" className="mt-1 w-full text-left text-sm">
      <thead className="text-xs uppercase text-slate-500">
        <tr>
          <th className={TH}>Date</th>
          <th className={TH}>Action</th>
          <th className={TH}>Final category</th>
          <th className={TH}>Method</th>
          <th className={TH}>Transcript problem</th>
          <th className={TH}>Note</th>
          <th className={TH}>Reviewer</th>
        </tr>
      </thead>
      <tbody>
        {reviews.map((v) => (
          <tr key={v.id} data-testid="review-row" className="border-t border-slate-200">
            <td className={`${TD} whitespace-nowrap`}>{formatDate(v.reviewed_at)}</td>
            <td className={TD}>
              {v.action === 'discard' && v.undone_at
                ? `discard (undone ${formatDate(v.undone_at)})`
                : v.action.replaceAll('_', ' ')}
            </td>
            <td className={TD}>{categoryLabel(v.final_category_name, v.final_category_version)}</td>
            <td className={TD}>{v.method ?? '–'}</td>
            <td className={TD}>
              {v.transcript_issue ? <span className="font-medium text-amber-800">yes</span> : '–'}
            </td>
            <td className={`${TD} whitespace-pre-wrap`}>{v.note ?? '–'}</td>
            <td className={TD}>{v.reviewer ?? '–'}</td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

export function RecordingPage({ id }: { id: string }) {
  const rec = useRecording(id)
  const undiscard = useUndiscard()
  const audio = useRef<HTMLAudioElement>(null)

  if (rec.isPending) return <p className="text-slate-500">Loading…</p>
  if (rec.isError) {
    if (rec.error instanceof ApiError && rec.error.status === 404) {
      return (
        <section>
          <h1 className="text-2xl font-semibold">Recording not found</h1>
          <p className="mt-2">
            <Link to="/" className="text-blue-700 underline">
              Back to status
            </Link>
          </p>
        </section>
      )
    }
    return <ErrorBanner error={rec.error} />
  }
  const r = rec.data
  const fields: [string, React.ReactNode][] = [
    ['Original name', r.original_name],
    ['Device path', r.device_path ?? '–'],
    ['Archive path', r.archive_path ?? '–'],
    ['Size', formatBytes(r.size_bytes)],
    ['Duration', formatDuration(r.duration_s)],
    ['Origin', r.origin],
    ['Recorded', formatDate(r.recorded_at)],
    ['Pulled', formatDate(r.pulled_at)],
  ]
  return (
    <section>
      <h1 className="text-2xl font-semibold">{r.original_name}</h1>
      <div className="mt-2 flex items-center gap-2">
        <Chip value={r.transfer_state} />
        <Chip value={r.pipeline_stage} />
        <TraceLink traceId={r.trace_id} />
      </div>
      {r.error_code && <ErrorBanner error={new ApiError(0, r.error_code, r.error_message ?? '')} />}
      <dl className="mt-4 grid grid-cols-[10rem_1fr] gap-y-1 text-sm">
        {fields.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="text-slate-500">{k}</dt>
            <dd className="break-all">{v}</dd>
          </div>
        ))}
      </dl>
      <audio ref={audio} className="mt-4" controls src={`/api/recordings/${r.id}/audio`} />

      {r.discarded_at && (
        <div className="mt-4">
          <p className="text-sm">Discarded {formatDate(r.discarded_at)}.</p>
          <button
            type="button"
            disabled={undiscard.isPending}
            onClick={() => undiscard.mutate(r.id)}
            className="mt-1 rounded border border-slate-300 bg-white px-2 py-1 text-sm hover:bg-slate-100"
          >
            Un-discard
          </button>
        </div>
      )}
      {undiscard.isError &&
        (isConflict(undiscard.error) ? (
          <Notice>state changed, refreshed</Notice>
        ) : (
          <ErrorBanner error={undiscard.error} />
        ))}

      <Section title="Timeline">
        <ol className="text-sm">
          {r.timeline.map((e, i) => (
            <li key={i} className="py-0.5">
              <span className="text-slate-500">{formatDate(e.at)}</span> {e.event}
              {e.error_code && <span className="text-red-700"> [{e.error_code}]</span>}
              {e.detail && <span className="text-slate-600"> – {e.detail}</span>}
            </li>
          ))}
        </ol>
      </Section>

      <Section title="Transcript">
        <TranscriptPanel
          transcripts={r.transcripts}
          recordedAt={r.recorded_at}
          latestJob={r.latest_job}
          onSeek={(sec) => {
            if (audio.current) {
              audio.current.currentTime = sec
              void audio.current.play?.()?.catch(() => undefined)
            }
          }}
        />
      </Section>
      <Section title="Suggestions" empty={r.suggestions.length === 0 ? 'No suggestions yet.' : undefined}>
        <SuggestionsTable suggestions={r.suggestions} />
      </Section>
      <Section title="Reviews" empty={r.reviews.length === 0 ? 'No reviews yet.' : undefined}>
        <ReviewsTable reviews={r.reviews} />
      </Section>
      <Section title="Assignment" empty={r.assignment ? undefined : 'Not assigned to a category.'}>
        {r.assignment && (
          <p className="text-sm">
            <span className="font-medium">
              {r.assignment.category_name ?? r.assignment.category_id} (v{r.assignment.category_version})
            </span>{' '}
            <span className="text-slate-500">assigned {formatDate(r.assignment.assigned_at)}</span>
          </p>
        )}
      </Section>

      <Section title="Transfer items" empty={r.transfer_items.length === 0 ? 'No transfer items.' : undefined}>
        <table className="w-full text-left text-xs">
          <thead className="text-slate-500">
            <tr>
              <th className="px-2 py-1">Device path</th>
              <th className="px-2 py-1">Copy</th>
              <th className="px-2 py-1">Archive</th>
              <th className="px-2 py-1">Error</th>
            </tr>
          </thead>
          <tbody>
            {r.transfer_items.map((i) => (
              <tr key={i.id} className="border-t border-slate-200">
                <td className="px-2 py-1">{i.device_path}</td>
                <td className="px-2 py-1">{i.copy_outcome}</td>
                <td className="px-2 py-1">{i.archive_outcome}</td>
                <td className="px-2 py-1">{i.error_code ? `${i.error_code}: ${i.error_message ?? ''}` : '–'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Section>
    </section>
  )
}
