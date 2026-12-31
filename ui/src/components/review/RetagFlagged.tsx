// SPDX-License-Identifier: AGPL-3.0-or-later
import { useRetagFlagged } from '../../api/review'
import type { Bucket } from '../../api/review'
import { ErrorBanner, Notice } from '../ErrorBanner'
import { BUCKET_LABELS } from './present'

/** "Re-tag all flagged" for one queue. Keyed by queue in the parent, so a result is not shown on another tab. */
export function RetagFlagged({ bucket }: { bucket: Bucket }) {
  const retag = useRetagFlagged()
  return (
    <div>
      <button
        type="button"
        disabled={retag.isPending}
        onClick={() => retag.mutate(bucket)}
        className="rounded border border-slate-300 bg-white px-2 py-1 text-sm hover:bg-slate-100 disabled:opacity-50"
      >
        Re-tag all flagged
      </button>
      {retag.isSuccess && (
        <Notice>
          Queued {retag.data.queued} re-tag {retag.data.queued === 1 ? 'job' : 'jobs'} for the{' '}
          {BUCKET_LABELS[bucket].toLowerCase()} queue.
        </Notice>
      )}
      {retag.isError && <ErrorBanner error={retag.error} />}
    </div>
  )
}
