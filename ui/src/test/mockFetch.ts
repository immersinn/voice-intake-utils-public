// SPDX-License-Identifier: AGPL-3.0-or-later
import { vi } from 'vitest'

export type MockReply = { status?: number; body?: unknown }
export type MockHandler = (req: { url: URL; body: unknown }) => MockReply
export type Call = { method: string; path: string; search: URLSearchParams; body: unknown }

/** Stubs `fetch`. Keys are `"METHOD /path"`; handlers may be a fixed body or a function. */
export function mockFetch(routes: Record<string, MockReply | MockHandler>) {
  const calls: Call[] = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: Request | string) => {
      const req = typeof input === 'string' ? new Request(input) : input
      const url = new URL(req.url)
      const text = req.method === 'GET' ? '' : await req.clone().text()
      const body = text ? JSON.parse(text) : undefined
      calls.push({ method: req.method, path: url.pathname, search: url.searchParams, body })
      const route = routes[`${req.method} ${url.pathname}`]
      if (!route) return Response.json({ code: 'not_found', message: 'no mock', field: null }, { status: 404 })
      const reply = typeof route === 'function' ? route({ url, body }) : route
      return Response.json(reply.body ?? {}, { status: reply.status ?? 200 })
    }),
  )
  return { calls, count: (method: string, path: string) => calls.filter((c) => c.method === method && c.path === path).length }
}

/**
 * Wraps the stubbed `fetch` so that requests matching `hold` wait until `release()` is called, which keeps a mutation
 * pending for as long as a test needs. Call it after `mockFetch`. `started` counts the held requests that were sent.
 */
export function holdRequests(hold: (req: Request) => boolean) {
  const inner = globalThis.fetch
  let release: () => void = () => {}
  const gate = new Promise<void>((resolve) => {
    release = resolve
  })
  const state = { started: 0, release: () => release() }
  vi.stubGlobal('fetch', async (input: Request | string) => {
    const req = typeof input === 'string' ? new Request(input) : input
    if (hold(req)) {
      state.started += 1
      await gate
    }
    return inner(input)
  })
  return state
}
