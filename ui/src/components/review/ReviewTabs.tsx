// SPDX-License-Identifier: AGPL-3.0-or-later
import { useRef } from 'react'
import type { KeyboardEvent } from 'react'
import { BUCKETS } from '../../api/review'
import type { Bucket, ReviewQueueSummary } from '../../api/review'
import { BUCKET_LABELS } from './present'

export function ReviewTabs({
  active,
  summary,
  locked = false,
  onChange,
}: {
  active: Bucket
  summary: ReviewQueueSummary | undefined
  /** A decision is in flight: the tabs stay visible but do not switch queues. */
  locked?: boolean
  onChange: (bucket: Bucket) => void
}) {
  const tabs = useRef<Partial<Record<Bucket, HTMLButtonElement | null>>>({})

  // WAI-ARIA tabs pattern: one tab stop (the selected tab); Left/Right move between tabs and wrap, Home/End jump to the
  // ends, and selection follows focus. While a decision is in flight the queue cannot change, so the keys do nothing.
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const at = BUCKETS.indexOf(active)
    const next = {
      ArrowRight: BUCKETS[(at + 1) % BUCKETS.length],
      ArrowLeft: BUCKETS[(at - 1 + BUCKETS.length) % BUCKETS.length],
      Home: BUCKETS[0],
      End: BUCKETS[BUCKETS.length - 1],
    }[event.key]
    if (next === undefined) return
    event.preventDefault()
    if (locked || next === active) return
    onChange(next)
    tabs.current[next]?.focus()
  }

  return (
    <div
      role="tablist"
      aria-label="Review queues"
      className="flex gap-1 border-b border-slate-200"
      onKeyDown={onKeyDown}
    >
      {BUCKETS.map((b) => {
        const selected = b === active
        const flagged = summary?.flagged[b] ?? 0
        return (
          <button
            key={b}
            ref={(el) => {
              tabs.current[b] = el
            }}
            type="button"
            role="tab"
            tabIndex={selected ? 0 : -1}
            id={`review-tab-${b}`}
            aria-selected={selected}
            aria-controls="review-panel"
            aria-disabled={locked || undefined}
            onClick={() => onChange(b)}
            className={`-mb-px border-b-2 px-3 py-2 text-sm ${
              selected ? 'border-slate-900 font-semibold' : 'border-transparent text-slate-600 hover:text-slate-900'
            } ${locked ? 'opacity-60' : ''}`}
          >
            {BUCKET_LABELS[b]}{' '}
            <span className="rounded-full bg-slate-200 px-2 py-0.5 text-xs">{summary?.pending[b] ?? '–'}</span>
            {flagged > 0 && (
              <>
                {' '}
                <span className="text-xs text-amber-800">{flagged} flagged</span>
              </>
            )}
          </button>
        )
      })}
    </div>
  )
}
