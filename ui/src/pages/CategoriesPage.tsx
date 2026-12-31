// SPDX-License-Identifier: AGPL-3.0-or-later
import { Link } from '@tanstack/react-router'
import { useState } from 'react'
import { useCategories, usePatchCategory } from '../api/categories'
import type { CategoryEditResult, CategoryPatch, CategoryRow } from '../api/categories'
import { isConflict } from '../api/client'
import { CategoryHistory } from '../components/categories/CategoryHistory'
import { CreateCategoryForm, EditCategoryForm } from '../components/categories/CategoryForms'
import { ErrorBanner, Notice } from '../components/ErrorBanner'

type Feedback = { kind: 'saved'; message: string; flagged: number } | { kind: 'stale'; name: string }

const button = 'rounded border border-slate-300 bg-white px-2 py-1 text-sm hover:bg-slate-100 disabled:opacity-50'
const COLUMNS = ['Name', 'Kind', 'Description', 'Version', 'Origin', 'Active', 'Usage', 'Actions']

function CategoryTableRow({
  category: c,
  busy,
  editLocked,
  onEdit,
  onToggle,
  onHistory,
}: {
  category: CategoryRow
  busy: boolean
  /** A save is in flight: opening another editor would reset it and drop its feedback. */
  editLocked: boolean
  onEdit: () => void
  onToggle: () => void
  onHistory: () => void
}) {
  return (
    <tr data-testid="category-row" className={`border-t border-slate-200 align-top ${c.active ? '' : 'text-slate-500'}`}>
      <td className="px-2 py-2 font-medium">{c.name}</td>
      <td className="px-2 py-2">{c.kind}</td>
      <td className="px-2 py-2 whitespace-pre-wrap">{c.description}</td>
      <td className="px-2 py-2">{c.version}</td>
      <td className="px-2 py-2">{c.origin}</td>
      <td className="px-2 py-2">{c.active ? 'yes' : 'no'}</td>
      <td className="px-2 py-2">{c.usage_count}</td>
      <td className="px-2 py-2 space-x-2 whitespace-nowrap">
        <button
          type="button"
          className={button}
          aria-label={`Edit ${c.name}`}
          disabled={editLocked}
          onClick={onEdit}
        >
          Edit
        </button>
        <button
          type="button"
          className={button}
          disabled={busy}
          aria-label={`${c.active ? 'Deactivate' : 'Activate'} ${c.name}`}
          onClick={onToggle}
        >
          {c.active ? 'Deactivate' : 'Activate'}
        </button>
        <button type="button" className={button} aria-label={`History of ${c.name}`} onClick={onHistory}>
          History
        </button>
      </td>
    </tr>
  )
}

export function CategoriesPage() {
  const categories = useCategories()
  const edit = usePatchCategory()
  const toggle = usePatchCategory()
  const [editingId, setEditingId] = useState<string | null>(null)
  const [historyId, setHistoryId] = useState<string | null>(null)
  const [feedback, setFeedback] = useState<Feedback | null>(null)
  const items = categories.data?.items ?? []
  const history = items.find((c) => c.id === historyId)

  const saved = (message: string, flagged = 0) => setFeedback({ kind: 'saved', message, flagged })
  const announce = ({ category: c, changed, flagged }: CategoryEditResult) =>
    changed
      ? saved(`Saved "${c.name}" as version ${c.version}.`, flagged)
      : saved(`No changes to "${c.name}"; it stays at version ${c.version}.`)
  // The mutation refetches the list before these callbacks run, so a 409 has already reloaded the category.
  const stale = (name: string) => (error: unknown) => {
    if (isConflict(error)) setFeedback({ kind: 'stale', name })
  }

  function startEdit(c: CategoryRow) {
    edit.reset()
    setFeedback(null)
    setEditingId(c.id)
  }
  function saveEdit(c: CategoryRow, body: CategoryPatch) {
    setFeedback(null)
    edit.mutate(
      { id: c.id, body },
      {
        onSuccess: (result) => {
          setEditingId(null)
          announce(result)
        },
        onError: stale(c.name),
      },
    )
  }
  function toggleActive(c: CategoryRow) {
    setFeedback(null)
    toggle.reset()
    toggle.mutate(
      { id: c.id, body: { expected_version: c.version, active: !c.active } },
      { onSuccess: announce, onError: stale(c.name) },
    )
  }

  return (
    <section>
      <h1 className="text-2xl font-semibold">Categories</h1>
      <ErrorBanner error={categories.error} />
      {feedback?.kind === 'saved' && (
        <>
          <Notice>{feedback.message}</Notice>
          {feedback.flagged > 0 && (
            <Notice>
              {feedback.flagged} pending suggestion{feedback.flagged === 1 ? '' : 's'} flagged.{' '}
              <Link to="/review" className="text-blue-700 underline">
                Open the review queue
              </Link>
            </Notice>
          )}
        </>
      )}
      {feedback?.kind === 'stale' && (
        <Notice>
          &quot;{feedback.name}&quot; was changed elsewhere. It has been reloaded; check its current values and save
          again.
        </Notice>
      )}
      {!isConflict(toggle.error) && <ErrorBanner error={toggle.error} />}

      <table aria-label="Categories" className="mt-4 w-full bg-white text-left text-sm">
        <thead className="text-xs uppercase text-slate-500">
          <tr>
            {COLUMNS.map((name) => (
              <th key={name} className="px-2 py-1">
                {name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {categories.isPending && (
            <tr>
              <td colSpan={COLUMNS.length} className="px-2 py-3 text-slate-500">
                Loading…
              </td>
            </tr>
          )}
          {categories.data && items.length === 0 && (
            <tr>
              <td colSpan={COLUMNS.length} className="px-2 py-3 text-slate-500">
                No categories yet.
              </td>
            </tr>
          )}
          {items.map((c) =>
            editingId === c.id ? (
              <tr key={c.id} className="border-t border-slate-200">
                <td colSpan={COLUMNS.length} className="px-2 py-2">
                  <EditCategoryForm
                    key={`${c.id}:${c.version}`}
                    category={c}
                    pending={edit.isPending}
                    error={edit.error}
                    onSubmit={(body) => saveEdit(c, body)}
                    onCancel={() => setEditingId(null)}
                  />
                </td>
              </tr>
            ) : (
              <CategoryTableRow
                key={c.id}
                category={c}
                busy={toggle.isPending}
                editLocked={edit.isPending}
                onEdit={() => startEdit(c)}
                onToggle={() => toggleActive(c)}
                onHistory={() => setHistoryId(c.id)}
              />
            ),
          )}
        </tbody>
      </table>

      <CreateCategoryForm onCreated={(c) => saved(`Created "${c.name}" at version ${c.version}.`)} />
      {history && <CategoryHistory key={history.id} category={history} onClose={() => setHistoryId(null)} />}
    </section>
  )
}
