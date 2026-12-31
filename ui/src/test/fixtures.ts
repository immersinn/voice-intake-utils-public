// SPDX-License-Identifier: AGPL-3.0-or-later
import type {
  RecordingDetail,
  RecordingRow,
  Schemas,
  Stats,
  TranscriptDetail,
  TranscriptSummary,
  TransferRunDetail,
  TransferRunRow,
  WorkerHealth,
} from '../api/client'

export const ID1 = '11111111-1111-4111-8111-111111111111'
export const ID2 = '22222222-2222-4222-8222-222222222222'
export const RUN1 = '33333333-3333-4333-8333-333333333333'

export const stats = (over: Partial<Stats> = {}): Stats => ({
  pipeline_stages: { transferred: 3, transcribing: 0, transcribed: 4, tagging: 0, tagged: 5, reviewed: 6, discarded: 7, failed: 2 },
  transfer_states: { transferring: 0, archived: 20, archive_pending: 9, not_on_recorder: 1, failed: 1 },
  error_codes: { llm_error: 2 },
  buckets: { high: 0, low: 0, new: 0 },
  active_jobs: 0,
  ...over,
})

export const worker = (over: Partial<WorkerHealth> = {}): WorkerHealth => ({
  state: 'ok',
  last_seen_at: '2026-12-13T10:00:00Z',
  stt_model_name: 'parakeet-tdt-0.6b-v3',
  stt_model_version: '1',
  stt_state: 'ready',
  ...over,
})

export const health = (w: WorkerHealth | null = worker()) => ({ db: 'ok', llm_key_configured: true, worker: w })

export const recording = (over: Partial<RecordingRow> = {}): RecordingRow => ({
  id: ID1,
  original_name: 'REC001.mp3',
  source_folder: 'FOLDER_A',
  device_path: 'FOLDER_A/REC001.mp3',
  archive_path: 'FOLDER_A/archived/REC001.mp3',
  raw_path: '/raw/REC001.mp3',
  recorded_at: '2026-03-04T10:00:00',
  pulled_at: '2026-03-05T10:00:00',
  verified_at: '2026-03-05T10:00:05',
  archived_at: null,
  discarded_at: null,
  size_bytes: 2048,
  duration_s: 75,
  origin: 'device',
  status: 'verified',
  transfer_state: 'archived',
  pipeline_stage: 'transferred',
  error_code: null,
  error_message: null,
  archive_error: null,
  trace_id: 'abc123',
  latest_job: null,
  done_transcript_id: null,
  pending_suggestion_id: null,
  assignment: null,
  ...over,
})

export const failedRecording = (over: Partial<RecordingRow> = {}) =>
  recording({
    id: ID2,
    original_name: 'REC002.mp3',
    pipeline_stage: 'failed',
    error_code: 'llm_error',
    error_message: 'boom',
    latest_job: { id: 7, kind: 'tag', status: 'failed', attempts: 3, error_code: 'llm_error', last_error: 'boom', trace_id: null },
    ...over,
  })

export const detail = (over: Partial<RecordingDetail> = {}): RecordingDetail => ({
  ...recording(),
  timeline: [{ at: '2026-03-05T10:00:00', event: 'pulled', detail: null, error_code: null }],
  transfer_items: [],
  transcripts: [],
  suggestions: [],
  reviews: [],
  ...over,
})

export const SUG1 = '77777777-7777-4777-8777-777777777777'
export const SUG2 = '88888888-8888-4888-8888-888888888888'
export const REV1 = '99999999-9999-4999-8999-999999999999'
export const CAT_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'

type Suggestion = Schemas['SuggestionSummary']
type Review = Schemas['ReviewSummary']
type Assignment = Schemas['Assignment']

/** A pending, high-bucket suggestion for Journal at version 2. */
export const suggestion = (over: Partial<Suggestion> = {}): Suggestion => ({
  id: SUG1,
  status: 'pending',
  created_at: '2026-03-05T10:06:00',
  transcript_id: '55555555-5555-4555-8555-555555555555',
  bucket: 'high',
  confidence: 0.91,
  best_category_id: CAT_ID,
  best_category_name: 'Journal',
  best_category_version: 2,
  proposed_category: null,
  ...over,
})

/** A single accept of Journal at version 2, with no transcript problem and no note. */
export const review = (over: Partial<Review> = {}): Review => ({
  id: REV1,
  action: 'accept',
  reviewed_at: '2026-03-06T09:00:00',
  suggestion_id: SUG1,
  final_category_id: CAT_ID,
  final_category_name: 'Journal',
  final_category_version: 2,
  reviewer: 'immersinn',
  method: 'single',
  transcript_issue: false,
  note: null,
  undone_at: null,
  ...over,
})

export const assignment = (over: Partial<Assignment> = {}): Assignment => ({
  category_id: CAT_ID,
  category_name: 'Journal',
  category_version: 2,
  assigned_at: '2026-03-06T09:00:00',
  ...over,
})

export const TR1 = '55555555-5555-4555-8555-555555555555'
export const TR0 = '66666666-6666-4666-8666-666666666666'

export const transcriptSummary = (over: Partial<TranscriptSummary> = {}): TranscriptSummary => ({
  id: TR1,
  status: 'done',
  created_at: '2026-03-05T10:05:00',
  version: 2,
  engine: 'parakeet',
  model_name: 'parakeet-tdt',
  language: 'en',
  rtf: 0.04,
  error_code: null,
  ...over,
})

export const transcriptDetail = (over: Partial<TranscriptDetail> = {}): TranscriptDetail => ({
  ...transcriptSummary(),
  recording_id: ID1,
  model_version: 'v3',
  processing_s: 3.2,
  trace_id: 'tt1',
  md_path: 'transcriptions/x.md',
  json_path: 'transcriptions/x.json',
  duration_s: 75,
  segments: [
    { start: 0, end: 2.5, text: 'hello there' },
    { start: 65.2, end: 70, text: 'second line' },
  ],
  ...over,
})

export const run = (over: Partial<TransferRunRow> = {}): TransferRunRow => ({
  id: RUN1,
  device_label: 'IC RECORDER',
  device_id: 'dev',
  trigger: 'auto',
  status: 'partial',
  discovered: 3,
  copied: 2,
  duplicates: 0,
  failed: 0,
  archived: 1,
  archive_failed: 1,
  started_at: '2026-03-05T10:00:00',
  ended_at: '2026-03-05T10:01:00',
  error_code: null,
  trace_id: 'tr1',
  ...over,
})

export const runDetail = (over: Partial<TransferRunDetail> = {}): TransferRunDetail => ({
  ...run(),
  items: [
    {
      id: '44444444-4444-4444-8444-444444444444',
      run_id: RUN1,
      recording_id: ID1,
      recording_original_name: 'REC001.mp3',
      device_path: 'FOLDER_A/REC001.mp3',
      archive_path: null,
      copy_outcome: 'copied',
      archive_outcome: 'archive_failed',
      error_code: 'archive_error',
      error_message: 'read-only',
    },
  ],
  ...over,
})
