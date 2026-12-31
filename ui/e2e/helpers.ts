// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, type APIRequestContext, type Locator, type Page } from '@playwright/test'
import type { components } from '../src/api/schema'
import { BASE_URL } from './env'

type Schemas = components['schemas']
export type RecordingRow = Schemas['RecordingRow']
export type RecordingDetail = Schemas['RecordingDetail']
export type TranscriptDetail = Schemas['TranscriptDetail']
export type Stats = Schemas['Stats']
export type Bucket = Schemas['Bucket']
export type ReviewQueueSummary = Schemas['ReviewQueueSummary']
export type ReviewItemList = Schemas['ReviewItemList']
export type ReviewItemDetail = Schemas['ReviewItemDetail']
export type CategoryList = Schemas['CategoryList']
export type CategoryVersionList = Schemas['CategoryVersionList']

export type Scalar = string | number | boolean | null

// ---------------------------------------------------------------------------------------------------------------------
// API access. The expected values come from the API and the transcript's Markdown file, never from the page.

/** GET a JSON document from the API and fail with the URL when it is not a 200. */
export async function getJson<T>(request: APIRequestContext, path: string): Promise<T> {
  const response = await request.get(path)
  expect(response.status(), `GET ${path}`).toBe(200)
  return (await response.json()) as T
}

/** GET a text document (the transcript Markdown) and fail with the URL when it is not a 200. */
export async function getText(request: APIRequestContext, path: string): Promise<string> {
  const response = await request.get(path)
  expect(response.status(), `GET ${path}`).toBe(200)
  return await response.text()
}

/**
 * Every recording the API lists. Called while Playwright collects the tests (the test list is one test per
 * recording), so it uses plain `fetch` and names the base URL when the stack is not reachable.
 */
export async function listRecordings(): Promise<RecordingRow[]> {
  const items: RecordingRow[] = []
  const limit = 500 // the API's maximum page size
  for (;;) {
    const url = new URL(`/api/recordings?limit=${limit}&offset=${items.length}`, BASE_URL)
    let page: { items: RecordingRow[]; total: number }
    try {
      const response = await fetch(url)
      if (!response.ok) throw new Error(`HTTP ${response.status}`)
      page = (await response.json()) as { items: RecordingRow[]; total: number }
    } catch (error) {
      throw new Error(`cannot list recordings from ${url.href} (${String(error)}); is the stack up? (make compose-up)`)
    }
    items.push(...page.items)
    if (page.items.length === 0 || items.length >= page.total) return items
  }
}

/** The stages of a recording that has been tagged (a suggestion exists), with or without a review since. */
export const TAGGED_STAGES = ['tagged', 'reviewed', 'discarded']

/** Whether the API serves a route, probed while Playwright collects the tests so a spec can skip itself with the reason. */
export interface RouteProbe {
  available: boolean
  reason: string
}

const probes = new Map<string, Promise<RouteProbe>>()

/**
 * Probe a GET route of milestone 3 (`/api/review/summary` by default). Only a 404 (route missing) means the stack still
 * runs the older code, so the specs skip with the reason. Any other status that is not a 2xx (a 500 or 503 from a broken
 * endpoint) throws with the status and URL, so a broken endpoint fails the gate instead of skipping it; an unreachable
 * API throws too, as `listRecordings` does.
 */
export function routeProbe(path = '/api/review/summary'): Promise<RouteProbe> {
  let probe = probes.get(path)
  if (!probe) {
    probe = fetchStatus(path).then(({ status, href }) => {
      if (status >= 200 && status < 300) return { available: true, reason: '' }
      if (status === 404) {
        return {
          available: false,
          reason: `the API has no M3 routes (GET ${path} answered 404); rebuild the stack from the M3 branch (make compose-up)`,
        }
      }
      throw new Error(`GET ${href} answered ${status}, not 2xx or 404; the endpoint is broken, so the M3 specs do not skip`)
    })
    probes.set(path, probe)
  }
  return probe
}

async function fetchStatus(path: string): Promise<{ status: number; href: string }> {
  const url = new URL(path, BASE_URL)
  try {
    return { status: (await fetch(url)).status, href: url.href }
  } catch (error) {
    throw new Error(`cannot reach ${url.href} (${String(error)}); is the stack up? (make compose-up)`)
  }
}

/** Uncaught page errors and API responses with an error status, collected while a test runs. */
export function watchApiErrors(page: Page): string[] {
  const problems: string[] = []
  page.on('pageerror', (error) => problems.push(`page error: ${error.message}`))
  page.on('response', (response) => {
    if (new URL(response.url()).pathname.startsWith('/api/') && response.status() >= 400) {
      problems.push(`${response.status()} ${response.request().method()} ${response.url()}`)
    }
  })
  return problems
}

// ---------------------------------------------------------------------------------------------------------------------
// Transcript Markdown: a front matter block of `key: scalar` lines, then `[MM:SS] text` lines.

/** Parse the `---` front matter: JSON-style quoted strings, numbers, booleans and null. No YAML dependency needed. */
export function parseFrontMatter(markdown: string): Record<string, Scalar> {
  const block = /^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/.exec(markdown)
  if (!block) throw new Error('the Markdown has no front matter block')
  const out: Record<string, Scalar> = {}
  for (const line of block[1].split(/\r?\n/)) {
    if (line.trim() === '') continue
    const colon = line.indexOf(':')
    if (colon < 0) throw new Error(`front matter line without a colon: ${line}`)
    out[line.slice(0, colon).trim()] = parseScalar(line.slice(colon + 1).trim())
  }
  return out
}

function parseScalar(raw: string): Scalar {
  if (raw === '' || raw === 'null' || raw === '~') return null
  if (raw === 'true') return true
  if (raw === 'false') return false
  if (raw.startsWith('"')) return JSON.parse(raw) as string
  if (raw.startsWith("'") && raw.endsWith("'")) return raw.slice(1, -1).replaceAll("''", "'")
  if (/^-?\d+(\.\d+)?([eE][+-]?\d+)?$/.test(raw)) return Number(raw)
  return raw
}

/** The body's transcript lines as `[MM:SS]text` (the form the page renders a segment in). */
export function markdownSegmentLines(markdown: string): string[] {
  const lines: string[] = []
  for (const line of markdown.split(/\r?\n/)) {
    const match = /^(\[\d+(?::\d\d)+\]) (.*)$/.exec(line)
    if (match) lines.push(`${match[1]}${match[2]}`)
  }
  return lines
}

// ---------------------------------------------------------------------------------------------------------------------
// Formats. Re-implemented from the spec of what the page shows (src/components/format.ts), not imported from it, so a
// regression in the page's own formatter cannot make the test agree with itself.

/** `m:ss`, rounded to the whole second. */
export function formatDuration(seconds: number | null): string {
  if (seconds == null) return '–'
  const total = Math.round(seconds)
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, '0')}`
}

/** `[MM:SS]`, or `[H:MM:SS]` from one hour; the second is floored. */
export function formatTimestamp(seconds: number): string {
  const total = Math.floor(Math.max(seconds, 0))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = String(total % 60).padStart(2, '0')
  return h > 0 ? `[${h}:${String(m).padStart(2, '0')}:${s}]` : `[${String(m).padStart(2, '0')}:${s}]`
}

/** A confidence as the review page shows it: whole percent, or the dash. */
export const percent = (confidence: number | null | undefined): string =>
  confidence == null ? '–' : `${Math.round(confidence * 100)}%`

/** `Name (v2)`, or the dash without a name: how the recording page shows a category and its version. */
export const categoryLabel = (name: string | null | undefined, version: number | null | undefined): string =>
  name ? `${name}${version == null ? '' : ` (v${version})`}` : '–'

export const rtfText = (rtf: number | null | undefined): string => (rtf == null ? '–' : rtf.toFixed(3))
export const processingText = (seconds: number | null | undefined): string =>
  seconds == null ? '–' : `${seconds.toFixed(1)} s`

/** Whether two ISO timestamps are the same instant (the API and the file may write the offset differently). */
export const sameInstant = (a: string | null, b: string | null): boolean =>
  a === b || (a != null && b != null && new Date(a).getTime() === new Date(b).getTime())

// ---------------------------------------------------------------------------------------------------------------------
// Locators

/** The `<dd>` that follows the `<dt>` with exactly this label inside `scope`. */
export function fact(scope: Locator, label: string): Locator {
  const exactly = new RegExp(`^${label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`)
  return scope.locator('dt').filter({ hasText: exactly }).locator('xpath=following-sibling::dd[1]')
}
