// SPDX-License-Identifier: AGPL-3.0-or-later
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from './client'
import { pollIntervalMs, useConfig, useStats } from './hooks'
import type { components } from './schema'

type Schemas = components['schemas']
export type Bucket = Schemas['Bucket']
export type CategoryKind = Schemas['CategoryKind']
export type CategoryRow = Schemas['CategoryRow']
export type ReviewAction = Schemas['ReviewAction']
export type ReviewQueueSummary = Schemas['ReviewQueueSummary']
export type ReviewItemRow = Schemas['ReviewItemRow']
export type ReviewItemDetail = Schemas['ReviewItemDetail']
export type ProposedCategory = Schemas['ProposedCategory']
export type NewCategoryEdit = Schemas['NewCategoryEdit']
export type DecisionResponse = Schemas['DecisionResponse']
export type BulkAcceptResponse = Schemas['BulkAcceptResponse']
export type RetagResponse = Schemas['RetagResponse']

/** What the reviewer chose. `expected_status` is always `pending` (design D12) and is added by `useDecide`. */
export type DecisionInput = Omit<Schemas['DecisionRequest'], 'expected_status'>

export const BUCKETS: Bucket[] = ['high', 'low', 'new']
export const KINDS: CategoryKind[] = ['journal', 'article', 'project']
export const NOTE_MAX_LENGTH = 500
export const PAGE_SIZE = 50

/**
 * Re-tag only queues a job: the new suggestion arrives later, so the queue and its counts poll like the other pages
 * (`UI_POLL_S` while jobs are active, the idle rate otherwise) instead of relying on the invalidation after a click.
 */
function useReviewPoll() {
  const config = useConfig().data
  const stats = useStats().data
  return pollIntervalMs(config, stats)
}

export function useReviewSummary() {
  const refetchInterval = useReviewPoll()
  return useQuery({
    queryKey: ['review', 'summary'],
    queryFn: async () => unwrap(await api.GET('/api/review/summary')),
    refetchInterval,
  })
}

type ItemPages = { pages: { items: ReviewItemRow[]; total: number }[] }
const flatten = (data: ItemPages) => ({
  items: data.pages.flatMap((p) => p.items),
  total: data.pages.at(-1)?.total ?? 0,
})

/** One queue, a page at a time. The server's cursor is a sort key, so a refetch after a decision stays exact. */
export function useReviewItems(bucket: Bucket) {
  const refetchInterval = useReviewPoll()
  return useInfiniteQuery({
    queryKey: ['review', 'items', bucket],
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ pageParam }) =>
      unwrap(
        await api.GET('/api/review/items', { params: { query: { bucket, cursor: pageParam, limit: PAGE_SIZE } } }),
      ),
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    select: flatten,
    refetchInterval,
  })
}

export function useReviewItem(id: string | undefined) {
  return useQuery({
    queryKey: ['review', 'item', id],
    enabled: id !== undefined,
    queryFn: async () =>
      unwrap(
        await api.GET('/api/review/items/{suggestion_id}', { params: { path: { suggestion_id: id as string } } }),
      ),
  })
}

const activeOnly = (data: { items: CategoryRow[] }) => data.items.filter((c) => c.active)

/** The categories a reviewer can pick for Change and Reject new: active ones only. */
export function useReviewCategories() {
  return useQuery({
    queryKey: ['categories', 'review'],
    queryFn: async () => unwrap(await api.GET('/api/categories')),
    select: activeOnly,
  })
}

const REFRESHED = ['review', 'stats', 'recordings', 'recording', 'categories']

/** Mutations refetch on success and on failure, so a 409 leaves fresh queues behind. Accept new also adds a category. */
function useRefreshReview() {
  const client = useQueryClient()
  return () => Promise.all(REFRESHED.map((key) => client.invalidateQueries({ queryKey: [key] })))
}

export function useDecide() {
  const refresh = useRefreshReview()
  return useMutation({
    mutationFn: async ({ id, body }: { id: string; body: DecisionInput }) =>
      unwrap(
        await api.POST('/api/review/items/{suggestion_id}/decision', {
          params: { path: { suggestion_id: id } },
          body: { ...body, expected_status: 'pending' },
        }),
      ),
    onSettled: refresh,
  })
}

export function useRetagItem() {
  const refresh = useRefreshReview()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.POST('/api/review/items/{suggestion_id}/retag', { params: { path: { suggestion_id: id } } }),
      ),
    onSettled: refresh,
  })
}

export function useRetagFlagged() {
  const refresh = useRefreshReview()
  return useMutation({
    mutationFn: async (bucket: Bucket) =>
      unwrap(await api.POST('/api/review/retag-flagged', { body: { bucket } })),
    onSettled: refresh,
  })
}

export function useBulkAccept() {
  const refresh = useRefreshReview()
  return useMutation({
    mutationFn: async (ids: string[]) => unwrap(await api.POST('/api/review/bulk-accept', { body: { ids } })),
    onSettled: refresh,
  })
}
