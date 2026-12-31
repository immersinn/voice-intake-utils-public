// SPDX-License-Identifier: AGPL-3.0-or-later
import type { ReviewItemRow } from '../../api/review'
import { formatDate } from '../format'
import { itemTitle, percent } from './present'

function Row({
  item,
  selected,
  locked,
  onSelect,
}: {
  item: ReviewItemRow
  selected: boolean
  locked: boolean
  onSelect: () => void
}) {
  return (
    <li>
      <button
        type="button"
        aria-current={selected ? 'true' : undefined}
        aria-disabled={locked || undefined}
        onClick={onSelect}
        className={`block w-full border-b border-slate-200 px-3 py-2 text-left text-sm hover:bg-slate-100 ${
          selected ? 'bg-sky-50 ring-1 ring-sky-300 ring-inset' : 'bg-white'
        } ${locked ? 'opacity-60' : ''}`}
      >
        <span className="block font-medium">{itemTitle(item)}</span>
        <span className="block text-xs text-slate-500">
          {formatDate(item.recorded_at ?? item.pulled_at)}
          {item.source_folder ? ` · ${item.source_folder}` : ''}
          {item.confidence != null ? ` · ${percent(item.confidence)}` : ''}
        </span>
        {(item.category_edited || item.already_reviewed) && (
          <span className="mt-1 flex gap-1 text-xs">
            {item.category_edited && (
              <span
                className="rounded bg-amber-100 px-1.5 text-amber-900"
                title="category edited since this suggestion"
              >
                edited
              </span>
            )}
            {item.already_reviewed && (
              <span className="rounded bg-amber-100 px-1.5 text-amber-900" title="recording already has a category">
                reviewed
              </span>
            )}
          </span>
        )}
      </button>
    </li>
  )
}

export function ReviewList({
  items,
  total,
  selectedIndex,
  hasMore,
  loadingMore,
  locked,
  onSelect,
  onLoadMore,
}: {
  items: ReviewItemRow[]
  total: number
  selectedIndex: number
  hasMore: boolean
  loadingMore: boolean
  /** A decision is in flight: rows stay visible but do not change the selection. */
  locked: boolean
  onSelect: (index: number) => void
  onLoadMore: () => void
}) {
  if (items.length === 0) return <p className="text-sm text-slate-500">Nothing to review in this queue.</p>
  return (
    <div>
      <ul aria-label="Review items" className="rounded border border-slate-200">
        {items.map((item, i) => (
          <Row
            key={item.id}
            item={item}
            selected={i === selectedIndex}
            locked={locked}
            onSelect={() => onSelect(i)}
          />
        ))}
      </ul>
      <p className="mt-1 text-xs text-slate-500">
        Showing {items.length} of {total}
      </p>
      {hasMore && (
        <button
          type="button"
          disabled={loadingMore}
          onClick={onLoadMore}
          className="mt-1 rounded border border-slate-300 bg-white px-2 py-1 text-sm hover:bg-slate-100 disabled:opacity-50"
        >
          Load more
        </button>
      )}
    </div>
  )
}
