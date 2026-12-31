// SPDX-License-Identifier: AGPL-3.0-or-later
import type {
  BulkAcceptResponse,
  CategoryRow,
  DecisionResponse,
  ReviewItemDetail,
  ReviewItemRow,
  ReviewQueueSummary,
} from '../api/review'

export const SUG1 = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa1'
export const SUG2 = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa2'
export const SUG3 = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa3'
export const REC1 = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb1'
export const REC2 = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb2'
export const REC3 = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbb3'
export const TRN1 = 'dddddddd-dddd-4ddd-8ddd-ddddddddddd1'
export const TRN2 = 'dddddddd-dddd-4ddd-8ddd-ddddddddddd2'
export const TRN3 = 'dddddddd-dddd-4ddd-8ddd-ddddddddddd3'
export const CAT_JOURNAL = 'cccccccc-cccc-4ccc-8ccc-ccccccccccc1'
export const CAT_ARTICLE = 'cccccccc-cccc-4ccc-8ccc-ccccccccccc2'
export const CAT_OLD = 'cccccccc-cccc-4ccc-8ccc-ccccccccccc3'

export const reviewRow = (over: Partial<ReviewItemRow> = {}): ReviewItemRow => ({
  id: SUG1,
  recording_id: REC1,
  transcript_id: TRN1,
  original_name: 'REC001.mp3',
  source_folder: 'FOLDER_A',
  recorded_at: '2026-03-04T10:00:00',
  pulled_at: '2026-03-05T10:00:00',
  discarded_at: null,
  bucket: 'high',
  status: 'pending',
  confidence: 0.92,
  best_category_id: CAT_JOURNAL,
  best_category_name: 'Journal',
  best_category_version: 2,
  best_category_current_version: 2,
  best_category_active: true,
  category_edited: false,
  already_reviewed: false,
  assignment: null,
  proposed_category: null,
  created_at: '2026-03-05T11:00:00',
  ...over,
})

/** A second and third item, so list order, "next item" and bulk accept have something to move over. */
export const reviewRow2 = (over: Partial<ReviewItemRow> = {}) =>
  reviewRow({
    id: SUG2,
    recording_id: REC2,
    transcript_id: TRN2,
    original_name: 'REC002.mp3',
    source_folder: 'FOLDER_B',
    recorded_at: '2026-03-04T11:00:00',
    confidence: 0.81,
    best_category_id: CAT_ARTICLE,
    best_category_name: 'Article',
    best_category_version: 1,
    best_category_current_version: 1,
    ...over,
  })

export const reviewRow3 = (over: Partial<ReviewItemRow> = {}) =>
  reviewRow({
    id: SUG3,
    recording_id: REC3,
    transcript_id: TRN3,
    original_name: 'REC003.mp3',
    recorded_at: '2026-03-04T12:00:00',
    ...over,
  })

export const newRow = (over: Partial<ReviewItemRow> = {}) =>
  reviewRow({
    bucket: 'new',
    confidence: 0.4,
    best_category_id: null,
    best_category_name: null,
    best_category_version: null,
    best_category_current_version: null,
    best_category_active: null,
    proposed_category: {
      name: 'Home Renovation',
      kind: 'project',
      description: 'Notes about the house renovation',
      rationale: 'Several recordings talk about the kitchen',
    },
    ...over,
  })

export const reviewDetail = (over: Partial<ReviewItemDetail> = {}): ReviewItemDetail => ({
  ...reviewRow(),
  rationale: 'Talks about the day and feelings',
  alternatives: [
    { category_id: CAT_ARTICLE, category_name: 'Article', category_version: 1, confidence: 0.35 },
    { category_id: CAT_OLD, category_name: null, category_version: 1, confidence: 0.1 },
  ],
  excerpt: 'Today I went to the market and thought about the kitchen.',
  classifier_version: {
    id: 'ffffffff-ffff-4fff-8fff-fffffffffff1',
    created_at: '2026-03-01T10:00:00',
    model: 'claude',
    n_chars: 2000,
    provider: 'anthropic',
    schema_version: 1,
  },
  duration_s: 75,
  transcript_url: `/api/transcripts/${TRN1}`,
  audio_url: `/api/recordings/${REC1}/audio`,
  ...over,
})

export const reviewSummary = (over: Partial<ReviewQueueSummary> = {}): ReviewQueueSummary => ({
  pending: { high: 3, low: 2, new: 1 },
  flagged: { high: 0, low: 0, new: 0 },
  ...over,
})

export const itemList = (items: ReviewItemRow[], over: { total?: number; next_cursor?: string | null } = {}) => ({
  items,
  total: over.total ?? items.length,
  next_cursor: over.next_cursor ?? null,
})

export const categoryRow = (over: Partial<CategoryRow> = {}): CategoryRow => ({
  id: CAT_JOURNAL,
  name: 'Journal',
  kind: 'journal',
  description: 'Personal journal entries',
  origin: 'human',
  active: true,
  version: 2,
  flagged_count: 0,
  usage_count: 4,
  created_at: '2026-03-01T10:00:00',
  updated_at: '2026-03-02T10:00:00',
  ...over,
})

export const categories = (): { items: CategoryRow[] } => ({
  items: [
    categoryRow(),
    categoryRow({ id: CAT_ARTICLE, name: 'Article', kind: 'article', version: 1 }),
    categoryRow({ id: CAT_OLD, name: 'Retired', kind: 'project', active: false }),
  ],
})

export const decisionResponse = (over: Partial<DecisionResponse> = {}): DecisionResponse => ({
  review: {
    id: 'eeeeeeee-eeee-4eee-8eee-eeeeeeeeeee1',
    action: 'accept',
    reviewed_at: '2026-03-06T10:00:00',
  },
  final_category: null,
  assignment: null,
  discarded_at: null,
  ...over,
})

export const bulkResult = (over: Partial<BulkAcceptResponse> = {}): BulkAcceptResponse => ({
  accepted: 1,
  accepted_ids: [SUG2],
  skipped: 1,
  skipped_ids: [SUG1],
  ...over,
})
