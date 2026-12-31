// SPDX-License-Identifier: AGPL-3.0-or-later
const tones: Record<string, string> = {
  failed: 'bg-red-100 text-red-800',
  archive_failed: 'bg-red-100 text-red-800',
  aborted: 'bg-red-100 text-red-800',
  partial: 'bg-amber-100 text-amber-800',
  archive_pending: 'bg-amber-100 text-amber-800',
  transferring: 'bg-sky-100 text-sky-800',
  running: 'bg-sky-100 text-sky-800',
  transcribing: 'bg-sky-100 text-sky-800',
  tagging: 'bg-sky-100 text-sky-800',
  archived: 'bg-emerald-100 text-emerald-800',
  succeeded: 'bg-emerald-100 text-emerald-800',
  reviewed: 'bg-emerald-100 text-emerald-800',
  tagged: 'bg-violet-100 text-violet-800',
  discarded: 'bg-slate-200 text-slate-600',
}

export function Chip({ value, label, title }: { value: string; label?: string; title?: string }) {
  return (
    <span
      data-testid={`chip-${value}`}
      title={title}
      className={`inline-block rounded-full px-2 py-0.5 text-xs font-medium ${tones[value] ?? 'bg-slate-100 text-slate-700'}`}
    >
      {label ?? value.replaceAll('_', ' ')}
    </span>
  )
}
