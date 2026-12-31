// SPDX-License-Identifier: AGPL-3.0-or-later
import { Link } from '@tanstack/react-router'
import { isConflict } from '../../api/client'
import { useRetagItem } from '../../api/review'
import type { ReviewItemDetail, ReviewItemRow } from '../../api/review'
import { Chip } from '../Chip'
import { ErrorBanner, Notice } from '../ErrorBanner'
import { formatDate, formatDuration } from '../format'
import { ItemFlags } from './ItemFlags'
import { percent } from './present'

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="contents">
      <dt className="text-slate-500">{label}</dt>
      <dd>{children}</dd>
    </div>
  )
}

/** Per-item re-tag. Keyed by item in the parent, so its result is dropped when the selection moves. */
function ItemRetag({ id }: { id: string }) {
  const retag = useRetagItem()
  return (
    <div className="mt-2">
      <button
        type="button"
        disabled={retag.isPending}
        onClick={() => retag.mutate(id)}
        className="rounded border border-slate-300 bg-white px-2 py-1 text-sm hover:bg-slate-100 disabled:opacity-50"
      >
        Re-tag
      </button>
      {retag.isSuccess && (
        <Notice>Re-tag queued. The new suggestion replaces this one once the worker has stored it.</Notice>
      )}
      {retag.isError &&
        (isConflict(retag.error) ? (
          <Notice>This item changed, so it was not re-tagged. The list is refreshed.</Notice>
        ) : (
          <ErrorBanner error={retag.error} />
        ))}
    </div>
  )
}

export function ReviewDetail({
  row,
  detail,
  loading,
  error,
}: {
  row: ReviewItemRow
  detail: ReviewItemDetail | undefined
  loading: boolean
  error: unknown
}) {
  const proposed = row.proposed_category
  return (
    <article aria-label="Review item" className="rounded border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-lg font-semibold">{row.original_name}</h2>
        <Chip value={row.bucket} />
      </div>
      <div className="mt-2">
        <ItemFlags item={row} />
      </div>
      {row.category_edited && <ItemRetag key={row.id} id={row.id} />}

      <dl className="mt-3 grid grid-cols-[10rem_1fr] gap-y-1 text-sm">
        <Fact label="Recorded">{formatDate(row.recorded_at ?? row.pulled_at)}</Fact>
        <Fact label="Folder">{row.source_folder ?? '–'}</Fact>
        <Fact label="Suggested category">
          {row.best_category_name ? (
            <>
              {row.best_category_name}
              {row.best_category_version != null && ` (v${row.best_category_version})`}
              {row.best_category_active === false && <span className="text-red-700"> inactive</span>}
            </>
          ) : (
            '–'
          )}
        </Fact>
        {proposed && (
          <Fact label="Proposed new category">
            <span className="font-medium">{proposed.name}</span> ({proposed.kind}): {proposed.description}
            {proposed.rationale && <span className="block text-slate-600">{proposed.rationale}</span>}
          </Fact>
        )}
        <Fact label="Confidence">{percent(row.confidence)}</Fact>
        <Fact label="Current assignment">
          {row.assignment
            ? `${row.assignment.category_name ?? row.assignment.category_id} (v${row.assignment.category_version})`
            : 'none'}
        </Fact>
        {detail && <Fact label="Duration">{formatDuration(detail.duration_s)}</Fact>}
      </dl>

      {loading && <p className="mt-3 text-sm text-slate-500">Loading…</p>}
      <ErrorBanner error={error} />
      {detail && (
        <>
          <section className="mt-3" aria-label="Rationale">
            <h3 className="text-sm font-semibold">Rationale</h3>
            <p className="text-sm">{detail.rationale ?? '–'}</p>
          </section>
          <section className="mt-3" aria-label="Alternatives">
            <h3 className="text-sm font-semibold">Alternatives</h3>
            {detail.alternatives.length === 0 ? (
              <p className="text-sm text-slate-500">None.</p>
            ) : (
              <ul className="text-sm">
                {detail.alternatives.map((a) => (
                  <li key={a.category_id}>
                    {a.category_name ?? a.category_id} ({percent(a.confidence)})
                  </li>
                ))}
              </ul>
            )}
          </section>
          <section className="mt-3" aria-label="Excerpt">
            <h3 className="text-sm font-semibold">Excerpt the classifier saw</h3>
            {detail.excerpt === null ? (
              <p className="text-sm text-slate-500">The transcript file is not available.</p>
            ) : (
              <blockquote className="mt-1 border-l-4 border-slate-200 pl-3 text-sm whitespace-pre-wrap">
                {detail.excerpt}
              </blockquote>
            )}
          </section>
          <audio className="mt-3" controls aria-label="Recording audio" src={detail.audio_url} />
        </>
      )}
      <p className="mt-3 space-x-3 text-sm">
        <a className="text-blue-700 underline" href={`/api/transcripts/${row.transcript_id}/markdown`}>
          Full transcript
        </a>
        <Link to="/recordings/$id" params={{ id: row.recording_id }} className="text-blue-700 underline">
          Recording detail
        </Link>
      </p>
    </article>
  )
}
