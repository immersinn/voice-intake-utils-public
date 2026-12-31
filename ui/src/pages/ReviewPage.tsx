// SPDX-License-Identifier: AGPL-3.0-or-later
import { useState } from 'react'
import { isConflict } from '../api/client'
import {
  useBulkAccept,
  useDecide,
  useReviewCategories,
  useReviewItem,
  useReviewItems,
  useReviewSummary,
} from '../api/review'
import type { Bucket, DecisionInput } from '../api/review'
import { ErrorBanner, Notice } from '../components/ErrorBanner'
import { BulkAccept } from '../components/review/BulkAccept'
import { DecisionPanel } from '../components/review/DecisionPanel'
import { RetagFlagged } from '../components/review/RetagFlagged'
import { ReviewDetail } from '../components/review/ReviewDetail'
import { ReviewList } from '../components/review/ReviewList'
import { ReviewTabs } from '../components/review/ReviewTabs'
import { useShortcutsPreference } from '../components/review/useReviewShortcuts'

/** The selected item: by id while it is in the list, else the item now at its old position (a decided item leaves). */
type Selection = { id: string | null; index: number }

export function ReviewPage() {
  const [bucket, setBucket] = useState<Bucket>('high')
  const [selection, setSelection] = useState<Selection>({ id: null, index: 0 })
  const [decisions, setDecisions] = useState(0)
  const [confirmingBulk, setConfirmingBulk] = useState(false)

  const summary = useReviewSummary()
  const queue = useReviewItems(bucket)
  const categories = useReviewCategories()
  const decide = useDecide()
  const bulk = useBulkAccept()
  const [shortcuts, setShortcuts] = useShortcutsPreference()
  // Moving to another item or queue resets the decision, which would drop the feedback of the one in flight; and a
  // single decision and a bulk accept never run together, so neither can turn the other into a 409.
  const locked = decide.isPending || bulk.isPending

  const items = queue.data?.items ?? []
  const byId = items.findIndex((i) => i.id === selection.id)
  // Keep the remembered position in step with the item's, so that when it leaves the queue later, its successor is the
  // item now at that position and not one from before an earlier item left.
  if (byId >= 0 && byId !== selection.index) setSelection({ id: selection.id, index: byId })
  const index = byId >= 0 ? byId : Math.min(selection.index, items.length - 1)
  const row = items[index]
  // The item shown without being picked (the first on load or after a tab switch, or the successor of one that left)
  // becomes the selection too, so a later poll keeps it in view and its unsaved note and flag are not dropped.
  if (row && byId < 0) setSelection({ id: row.id, index })
  const detail = useReviewItem(row?.id)

  const select = (i: number) => {
    if (locked) return
    const target = items[Math.max(0, Math.min(i, items.length - 1))]
    if (!target) return
    decide.reset()
    setSelection({ id: target.id, index: items.indexOf(target) })
  }
  const switchBucket = (b: Bucket) => {
    if (locked) return
    decide.reset()
    bulk.reset()
    setConfirmingBulk(false)
    setSelection({ id: null, index: 0 })
    setBucket(b)
  }
  const decideItem = (body: DecisionInput) => {
    if (!row) return
    // After the decision the item leaves the queue: move on to the one after it, or the one before if it was the last.
    const next = items[index + 1] ?? items[index - 1]
    const nextIndex = Math.max(0, Math.min(index, items.length - 2))
    decide.mutate(
      { id: row.id, body },
      {
        onSuccess: () => {
          setSelection({ id: next?.id ?? null, index: nextIndex })
          setDecisions((n) => n + 1)
        },
      },
    )
  }

  return (
    <section>
      <h1 className="text-2xl font-semibold">Review</h1>
      <ErrorBanner error={summary.error} />
      <ErrorBanner error={categories.error} />
      <div className="mt-4">
        <ReviewTabs active={bucket} summary={summary.data} locked={locked} onChange={switchBucket} />
      </div>

      <div id="review-panel" role="tabpanel" aria-labelledby={`review-tab-${bucket}`} className="mt-3">
        <div className="flex flex-wrap items-start gap-4">
          {bucket === 'high' && (
            <BulkAccept
              ids={items.map((i) => i.id)}
              bulk={bulk}
              disabled={decide.isPending}
              confirming={confirmingBulk}
              onConfirmingChange={setConfirmingBulk}
            />
          )}
          {(summary.data?.flagged[bucket] ?? 0) > 0 && <RetagFlagged key={bucket} bucket={bucket} />}
        </div>

        {isConflict(decide.error) && (
          <Notice>This item changed since you opened it, so the decision was not saved. The queue is refreshed.</Notice>
        )}
        <ErrorBanner error={queue.error} />
        {queue.isPending ? (
          <p className="mt-3 text-slate-500">Loading…</p>
        ) : (
          <div className="mt-3 grid gap-4 md:grid-cols-[22rem_1fr]">
            <ReviewList
              items={items}
              total={queue.data?.total ?? 0}
              selectedIndex={index}
              hasMore={queue.hasNextPage}
              loadingMore={queue.isFetchingNextPage}
              locked={locked}
              onSelect={select}
              onLoadMore={() => void queue.fetchNextPage()}
            />
            {row && (
              <div>
                <ReviewDetail row={row} detail={detail.data} loading={detail.isPending} error={detail.error} />
                <DecisionPanel
                  key={`${row.id}:${decisions}`}
                  row={row}
                  categories={categories.data ?? []}
                  busy={locked}
                  error={decide.error}
                  shortcutsEnabled={shortcuts && !confirmingBulk}
                  onDecide={decideItem}
                  onNavigate={(delta) => select(index + delta)}
                />
              </div>
            )}
          </div>
        )}
        <label className="mt-4 flex items-start gap-2 text-xs text-slate-500">
          <input
            type="checkbox"
            className="mt-0.5"
            checked={shortcuts}
            onChange={(e) => setShortcuts(e.target.checked)}
          />
          <span>
            Keyboard shortcuts: <kbd>a</kbd> accept, <kbd>c</kbd> change, <kbd>d</kbd> discard, <kbd>j</kbd> /{' '}
            <kbd>k</kbd> next and previous item.
          </span>
        </label>
      </div>
    </section>
  )
}
