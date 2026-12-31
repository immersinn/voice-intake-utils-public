// SPDX-License-Identifier: AGPL-3.0-or-later
import createClient from 'openapi-fetch'
import type { components, paths } from './schema'

export type Schemas = components['schemas']
export type RecordingRow = Schemas['RecordingRow']
export type RecordingDetail = Schemas['RecordingDetail']
export type TransferRunRow = Schemas['TransferRunRow']
export type TransferRunDetail = Schemas['TransferRunDetail']
export type TransferItemRow = Schemas['TransferItemRow']
export type TranscriptDetail = Schemas['TranscriptDetail']
export type TranscriptSummary = Schemas['TranscriptSummary']
export type Stats = Schemas['Stats']
export type WorkerHealth = Schemas['WorkerHealth']
export type PipelineStage = Schemas['PipelineStage']
export type TransferState = Schemas['TransferState']

// Resolve against the page origin: `new Request('/api/...')` is invalid outside a browser (tests).
// `fetch` is looked up per call so tests can stub `globalThis.fetch`.
export const api = createClient<paths>({
  baseUrl: typeof window === 'undefined' ? '/' : window.location.origin,
  fetch: (request) => globalThis.fetch(request),
})

/**
 * Error raised for any non-2xx response; carries the D14 error body. `message` reads `code: detail` for banners;
 * `detail` is the server message alone and `field` names the request field a 422 is about (`null` when it names none),
 * so a form can show the message next to that field.
 */
export class ApiError extends Error {
  status: number
  code: string
  field: string | null
  detail: string
  constructor(status: number, code: string, detail: string, field: string | null = null) {
    super(`${code}: ${detail}`)
    this.name = 'ApiError'
    this.status = status
    this.code = code
    this.field = field
    this.detail = detail
  }
}

type Result<T> = { data?: T; error?: unknown; response: Response }

export function unwrap<T>({ data, error, response }: Result<T>): T {
  if (error !== undefined || !response.ok) {
    const body = (error ?? {}) as { code?: unknown; message?: unknown; field?: unknown }
    throw new ApiError(
      response.status,
      typeof body.code === 'string' ? body.code : 'http_error',
      typeof body.message === 'string' ? body.message : response.statusText || `HTTP ${response.status}`,
      typeof body.field === 'string' ? body.field : null,
    )
  }
  return data as T
}

export const isConflict = (e: unknown) => e instanceof ApiError && e.status === 409
