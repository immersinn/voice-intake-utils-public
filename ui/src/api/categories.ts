// SPDX-License-Identifier: AGPL-3.0-or-later
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap } from './client'
import type { components } from './schema'

type Schemas = components['schemas']
export type CategoryRow = Schemas['CategoryRow']
export type CategoryKind = Schemas['CategoryKind']
export type CategoryCreate = Schemas['CategoryCreate']
export type CategoryPatch = Schemas['CategoryPatch']
export type CategoryEditResult = Schemas['CategoryEditResult']
export type CategoryVersionRow = Schemas['CategoryVersionRow']

export const CATEGORY_KINDS: CategoryKind[] = ['journal', 'article', 'project']

export function useCategories() {
  return useQuery({
    queryKey: ['categories'],
    queryFn: async () => unwrap(await api.GET('/api/categories')),
  })
}

export function useCategoryVersions(id: string) {
  return useQuery({
    queryKey: ['category-versions', id],
    queryFn: async () =>
      unwrap(
        await api.GET('/api/categories/{category_id}/versions', { params: { path: { category_id: id } } }),
      ),
  })
}

/** An edit changes what the review queues flag and the counts on the status page, so those refetch too. */
function useRefreshCategories() {
  const client = useQueryClient()
  return () =>
    Promise.all(
      ['categories', 'category-versions', 'review', 'stats'].map((key) => client.invalidateQueries({ queryKey: [key] })),
    )
}

/** Mutations refetch on success and on failure, so a 409 (stale version) leaves the current category behind. */
export function useCreateCategory() {
  const refresh = useRefreshCategories()
  return useMutation({
    mutationFn: async (body: CategoryCreate) => unwrap(await api.POST('/api/categories', { body })),
    onSettled: refresh,
  })
}

export function usePatchCategory() {
  const refresh = useRefreshCategories()
  return useMutation({
    mutationFn: async ({ id, body }: { id: string; body: CategoryPatch }) =>
      unwrap(
        await api.PATCH('/api/categories/{category_id}', { params: { path: { category_id: id } }, body }),
      ),
    onSettled: refresh,
  })
}
