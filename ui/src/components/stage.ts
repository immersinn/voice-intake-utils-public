// SPDX-License-Identifier: AGPL-3.0-or-later
import type { RecordingRow } from '../api/client'

export function stageLabel(r: RecordingRow): string {
  if (r.pipeline_stage === 'tagged') {
    return r.assignment
      ? `tagged – re-review pending (currently ${r.assignment.category_name ?? 'unknown'})`
      : 'tagged – awaiting review'
  }
  return r.pipeline_stage
}

/** Timestamp of the current stage, from what the API exposes; null when it exposes none. */
export function stageTimestamp(r: RecordingRow): string | null {
  switch (r.pipeline_stage) {
    case 'transferred':
      return r.verified_at ?? r.pulled_at
    case 'reviewed':
      return r.assignment?.assigned_at ?? null
    case 'discarded':
      return r.discarded_at
    default:
      return null
  }
}
