// SPDX-License-Identifier: AGPL-3.0-or-later
import type { ReviewItemRow } from '../../api/review'

type FlagFields = Pick<
  ReviewItemRow,
  'category_edited' | 'already_reviewed' | 'assignment' | 'best_category_version' | 'best_category_current_version'
>

const FLAG = 'rounded bg-amber-100 px-2 py-0.5 text-xs font-medium text-amber-900'

/** The two flags the server sets on an item (spec "Review queues"). The UI only displays them. */
export function ItemFlags({ item }: { item: FlagFields }) {
  if (!item.category_edited && !item.already_reviewed) return null
  return (
    <ul aria-label="Flags" className="flex flex-wrap gap-1">
      {item.category_edited && (
        <li className={FLAG}>
          category edited since this suggestion
          {item.best_category_version != null && item.best_category_current_version != null && (
            <span className="font-normal">
              {' '}
              (v{item.best_category_version} to v{item.best_category_current_version})
            </span>
          )}
        </li>
      )}
      {item.already_reviewed && (
        <li className={FLAG}>already reviewed as {item.assignment?.category_name ?? 'another category'}</li>
      )}
    </ul>
  )
}
