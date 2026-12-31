// SPDX-License-Identifier: AGPL-3.0-or-later
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from './client'
import type { PipelineStage, Stats, TransferState } from './client'

export const DEFAULT_POLL_MS = 5000
export const IDLE_POLL_MS = 30000

export type Config = Record<string, unknown>

/** Poll every `UI_POLL_S` while jobs are active, every 30 s otherwise (spec "Live updates"). */
export function pollIntervalMs(config: Config | undefined, stats: Pick<Stats, 'active_jobs'> | undefined): number {
  const configured = config?.UI_POLL_S
  const active = typeof configured === 'number' && configured > 0 ? configured * 1000 : DEFAULT_POLL_MS
  if (stats === undefined) return active
  return stats.active_jobs > 0 ? active : IDLE_POLL_MS
}

export function useConfig() {
  return useQuery({
    queryKey: ['config'],
    queryFn: async () => unwrap(await api.GET('/api/config')) as Config,
    staleTime: Infinity,
  })
}

export function useStats() {
  const config = useConfig().data
  return useQuery({
    queryKey: ['stats'],
    queryFn: async () => unwrap(await api.GET('/api/stats')),
    refetchInterval: (query) => pollIntervalMs(config, query.state.data),
  })
}

/** Worker liveness and engine state from `/api/health`, on the same schedule as the stats (spec "Worker status"). */
export function useHealth() {
  const config = useConfig().data
  const stats = useStats().data
  return useQuery({
    queryKey: ['health'],
    // A 503 (database down) carries `worker: null` and is an error here: the page reports API errors its own way.
    queryFn: async () => unwrap(await api.GET('/api/health')),
    refetchInterval: pollIntervalMs(config, stats),
  })
}

export type RecordingFilters = {
  stage?: PipelineStage | ''
  transfer_state?: TransferState | ''
  error_code?: string
  folder?: string
  q?: string
  limit?: number
  offset?: number
}

export function useRecordings(filters: RecordingFilters) {
  const config = useConfig().data
  const stats = useStats().data
  const query = {
    stage: filters.stage || undefined,
    transfer_state: filters.transfer_state || undefined,
    error_code: filters.error_code || undefined,
    folder: filters.folder || undefined,
    q: filters.q || undefined,
    limit: filters.limit ?? 50,
    offset: filters.offset ?? 0,
  }
  return useQuery({
    queryKey: ['recordings', query],
    queryFn: async () => unwrap(await api.GET('/api/recordings', { params: { query } })),
    refetchInterval: pollIntervalMs(config, stats),
    placeholderData: (previous) => previous,
  })
}

const ACTIVE_JOB = ['queued', 'running']

/** Refetches while a job or transcript of the recording is still active (spec "Live updates"). */
export function useRecording(id: string) {
  const config = useConfig().data
  return useQuery({
    queryKey: ['recording', id],
    queryFn: async () =>
      unwrap(await api.GET('/api/recordings/{recording_id}', { params: { path: { recording_id: id } } })),
    refetchInterval: (query) => {
      const r = query.state.data
      const active =
        r !== undefined &&
        ((r.latest_job !== null && ACTIVE_JOB.includes(r.latest_job.status)) ||
          r.transcripts.some((t) => t.status === 'running'))
      return active ? pollIntervalMs(config, { active_jobs: 1 }) : false
    },
  })
}

/** `status` is the summary's status from the recording detail: a change (running → done) refetches the detail. */
export function useTranscript(id: string | undefined, status?: string) {
  return useQuery({
    queryKey: ['transcript', id, status],
    enabled: id !== undefined,
    queryFn: async () =>
      unwrap(await api.GET('/api/transcripts/{transcript_id}', { params: { path: { transcript_id: id as string } } })),
  })
}

export function useTransfers() {
  return useQuery({
    queryKey: ['transfers'],
    queryFn: async () => unwrap(await api.GET('/api/transfers')),
  })
}

export function useTransfer(id: string, enabled = true) {
  return useQuery({
    queryKey: ['transfer', id],
    enabled,
    queryFn: async () => unwrap(await api.GET('/api/transfers/{run_id}', { params: { path: { run_id: id } } })),
  })
}

function useRefreshAll() {
  const client = useQueryClient()
  return () =>
    Promise.all([
      client.invalidateQueries({ queryKey: ['recordings'] }),
      client.invalidateQueries({ queryKey: ['recording'] }),
      client.invalidateQueries({ queryKey: ['stats'] }),
    ])
}

/** Mutations refetch on success and on failure, so a 409 (stale state) leaves fresh data behind. */
export function useRetry() {
  const refresh = useRefreshAll()
  return useMutation({
    mutationFn: async ({ id, stage }: { id: string; stage: 'transcribe' | 'tag' }) =>
      unwrap(
        await api.POST('/api/recordings/{recording_id}/retry', {
          params: { path: { recording_id: id } },
          body: { stage },
        }),
      ),
    onSettled: refresh,
  })
}

export function useUndiscard() {
  const refresh = useRefreshAll()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.POST('/api/recordings/{recording_id}/undiscard', { params: { path: { recording_id: id } } }),
      ),
    onSettled: refresh,
  })
}
