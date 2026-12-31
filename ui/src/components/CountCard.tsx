// SPDX-License-Identifier: AGPL-3.0-or-later
export function CountCard({ label, value }: { label: string; value: number | undefined }) {
  return (
    <div className="rounded border border-slate-200 bg-white px-4 py-3" data-testid={`count-${label}`}>
      <div className="text-xs uppercase tracking-wide text-slate-500">{label}</div>
      <div className="text-2xl font-semibold">{value ?? '–'}</div>
    </div>
  )
}
