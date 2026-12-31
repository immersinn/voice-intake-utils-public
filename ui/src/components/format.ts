// SPDX-License-Identifier: AGPL-3.0-or-later
export function formatDate(value: string | null | undefined): string {
  if (!value) return '–'
  const d = new Date(value)
  return Number.isNaN(d.getTime()) ? value : d.toLocaleString()
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KiB`
  return `${(n / 1024 / 1024).toFixed(1)} MiB`
}

export function formatDuration(s: number | null | undefined): string {
  if (s == null) return '–'
  const total = Math.round(s)
  const m = Math.floor(total / 60)
  return `${m}:${String(total % 60).padStart(2, '0')}`
}

/** `[MM:SS]`, or `[H:MM:SS]` from one hour, matching the Markdown the worker writes. */
export function formatTimestamp(s: number): string {
  const total = Math.floor(Math.max(s, 0))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const sec = String(total % 60).padStart(2, '0')
  return h > 0 ? `[${h}:${String(m).padStart(2, '0')}:${sec}]` : `[${String(m).padStart(2, '0')}:${sec}]`
}
