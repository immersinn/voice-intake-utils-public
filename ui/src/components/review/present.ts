// SPDX-License-Identifier: AGPL-3.0-or-later
import type { Bucket, ReviewItemRow } from '../../api/review'

export const BUCKET_LABELS: Record<Bucket, string> = { high: 'High', low: 'Low', new: 'New' }

export const percent = (confidence: number | null | undefined) =>
  confidence == null ? '–' : `${Math.round(confidence * 100)}%`

/** The category the row is about: the suggested one, or the proposed new one. */
export function itemTitle(item: ReviewItemRow): string {
  if (item.bucket === 'new' && item.proposed_category) return `New: ${item.proposed_category.name}`
  return item.best_category_name ?? item.proposed_category?.name ?? 'No category'
}
