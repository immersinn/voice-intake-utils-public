// SPDX-License-Identifier: AGPL-3.0-or-later
import { useState } from 'react'
import { isConflict } from '../../api/client'
import type { useBulkAccept } from '../../api/review'
import { ErrorBanner, Notice } from '../ErrorBanner'

const BUTTON = 'rounded border border-slate-300 bg-white px-2 py-1 text-sm hover:bg-slate-100 disabled:opacity-50'

/**
 * "Accept all shown" for the High queue, behind an inline confirmation. The ids shown when it is clicked are the batch:
 * polling may replace the list while the confirmation is open, and the batch confirmed is the one sent. The server skips
 * flagged items and reports how many (spec "Bulk accept of high-confidence items"). The mutation belongs to the page,
 * which locks single decisions and the queue tabs while it runs.
 */
export function BulkAccept({
  ids,
  bulk,
  disabled,
  confirming,
  onConfirmingChange,
}: {
  ids: string[]
  bulk: ReturnType<typeof useBulkAccept>
  disabled: boolean
  confirming: boolean
  onConfirmingChange: (confirming: boolean) => void
}) {
  const [batch, setBatch] = useState<string[]>([])
  return (
    <div>
      {confirming ? (
        <div role="group" aria-label="Confirm bulk accept" className="rounded border border-amber-300 bg-amber-50 p-3">
          <p className="text-sm">
            Accept the {batch.length} shown high-confidence {batch.length === 1 ? 'item' : 'items'} as suggested? Items
            whose category was edited, or that are already reviewed, are skipped.
          </p>
          <div className="mt-2 flex gap-2">
            <button
              type="button"
              disabled={bulk.isPending || disabled}
              onClick={() => bulk.mutate(batch, { onSettled: () => onConfirmingChange(false) })}
              className="rounded border border-slate-900 bg-slate-900 px-2 py-1 text-sm text-white hover:bg-slate-700 disabled:opacity-50"
            >
              Confirm accept all
            </button>
            <button
              type="button"
              disabled={bulk.isPending}
              onClick={() => onConfirmingChange(false)}
              className={BUTTON}
            >
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <button
          type="button"
          disabled={ids.length === 0 || bulk.isPending || disabled}
          onClick={() => {
            setBatch(ids)
            onConfirmingChange(true)
          }}
          className={BUTTON}
        >
          Accept all shown
        </button>
      )}
      {bulk.isSuccess && (
        <Notice>
          Accepted {bulk.data.accepted}, skipped {bulk.data.skipped}.
        </Notice>
      )}
      {bulk.isError &&
        (isConflict(bulk.error) ? (
          <Notice>The queue changed while you were looking at it, so nothing was accepted. It is refreshed.</Notice>
        ) : (
          <ErrorBanner error={bulk.error} />
        ))}
    </div>
  )
}
