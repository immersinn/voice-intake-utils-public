// SPDX-License-Identifier: AGPL-3.0-or-later
import { useState } from 'react'
import { useCategoryVersions } from '../../api/categories'
import type { CategoryRow, CategoryVersionRow } from '../../api/categories'
import { ErrorBanner } from '../ErrorBanner'
import { formatDate } from '../format'

type Field = 'name' | 'kind' | 'description' | 'active'
const FIELDS: { key: Field; label: string }[] = [
  { key: 'name', label: 'Name' },
  { key: 'kind', label: 'Kind' },
  { key: 'description', label: 'Description' },
  { key: 'active', label: 'Active' },
]

function shown(version: CategoryVersionRow, field: Field): string {
  return field === 'active' ? (version.active ? 'active' : 'inactive') : version[field]
}

/** Name, kind, description and active of two versions side by side; a changed field has `data-changed="true"`. */
function Comparison({ older, newer }: { older: CategoryVersionRow; newer: CategoryVersionRow }) {
  return (
    <table aria-label={`Comparison of versions ${older.version} and ${newer.version}`} className="mt-2 w-full text-left text-sm">
      <thead className="text-xs uppercase text-slate-500">
        <tr>
          <th className="px-2 py-1">Field</th>
          <th className="px-2 py-1">Version {older.version}</th>
          <th className="px-2 py-1">Version {newer.version}</th>
          <th className="px-2 py-1">
            <span className="sr-only">Changed</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {FIELDS.map(({ key, label }) => {
          const changed = shown(older, key) !== shown(newer, key)
          return (
            <tr
              key={key}
              data-field={key}
              data-changed={changed}
              className={`border-t border-slate-200 align-top ${changed ? 'bg-amber-100' : ''}`}
            >
              <th scope="row" className="px-2 py-1 font-medium">
                {label}
              </th>
              <td className="px-2 py-1 whitespace-pre-wrap">{shown(older, key)}</td>
              <td className="px-2 py-1 whitespace-pre-wrap">{shown(newer, key)}</td>
              <td className="px-2 py-1">
                {changed && (
                  <span className="rounded bg-amber-200 px-1 text-xs font-medium text-amber-900">changed</span>
                )}
              </td>
            </tr>
          )
        })}
      </tbody>
    </table>
  )
}

/**
 * Every version of a category, newest first, with its `edited_at`, `edited_by` and change note. Tick any two versions
 * to compare them; until the reader picks, the two newest are compared.
 */
export function CategoryHistory({ category, onClose }: { category: CategoryRow; onClose: () => void }) {
  const versions = useCategoryVersions(category.id)
  const [picked, setPicked] = useState<number[] | null>(null)
  const items = [...(versions.data?.items ?? [])].sort((a, b) => b.version - a.version)
  const selected = picked ?? items.slice(0, 2).map((v) => v.version)
  const chosen = items.filter((v) => selected.includes(v.version))
  // `items` is newest first, so the older of the two comes last.
  const [newer, older] = chosen
  const toggle = (version: number) =>
    setPicked(selected.includes(version) ? selected.filter((v) => v !== version) : [...selected, version].slice(-2))
  return (
    <aside
      aria-label={`History of ${category.name}`}
      className="fixed inset-y-0 right-0 z-10 w-full max-w-2xl overflow-y-auto border-l border-slate-300 bg-white p-4 shadow-xl"
    >
      <div className="flex items-baseline justify-between">
        <h2 className="text-lg font-semibold">History of {category.name}</h2>
        <button
          type="button"
          onClick={onClose}
          className="rounded border border-slate-300 bg-white px-2 py-1 text-sm hover:bg-slate-100"
        >
          Close
        </button>
      </div>
      {versions.isPending && <p className="mt-2 text-slate-500">Loading…</p>}
      <ErrorBanner error={versions.error} />
      {items.length > 0 && (
        <>
          <table aria-label="Versions" className="mt-3 w-full text-left text-sm">
            <thead className="text-xs uppercase text-slate-500">
              <tr>
                <th className="px-2 py-1">Compare</th>
                <th className="px-2 py-1">Version</th>
                <th className="px-2 py-1">Edited at</th>
                <th className="px-2 py-1">Edited by</th>
                <th className="px-2 py-1">Change note</th>
              </tr>
            </thead>
            <tbody>
              {items.map((v) => (
                <tr key={v.version} data-testid="version-row" className="border-t border-slate-200 align-top">
                  <td className="px-2 py-1">
                    <input
                      type="checkbox"
                      aria-label={`Select version ${v.version}`}
                      checked={selected.includes(v.version)}
                      onChange={() => toggle(v.version)}
                    />
                  </td>
                  <td className="px-2 py-1">{v.version}</td>
                  <td className="px-2 py-1 whitespace-nowrap">{formatDate(v.edited_at)}</td>
                  <td className="px-2 py-1">{v.edited_by}</td>
                  <td className="px-2 py-1">{v.change_note ?? '–'}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <h3 className="mt-4 font-semibold">Comparison</h3>
          {newer && older ? (
            <Comparison older={older} newer={newer} />
          ) : (
            <p className="mt-1 text-sm text-slate-500">
              {items.length < 2 ? 'Only one version, nothing to compare.' : 'Select two versions to compare.'}
            </p>
          )}
        </>
      )}
    </aside>
  )
}
