// SPDX-License-Identifier: AGPL-3.0-or-later
import { useState } from 'react'
import { useCreateCategory } from '../../api/categories'
import type { CategoryKind, CategoryPatch, CategoryRow } from '../../api/categories'
import { ApiError, isConflict } from '../../api/client'
import { ErrorBanner } from '../ErrorBanner'
import { CategoryFields } from './CategoryFields'
import type { CategoryDraft, FieldErrors } from './CategoryFields'

const FIELDS = ['name', 'kind', 'description']

/** A 422 about a form field goes next to it; a 409 is the page's "changed elsewhere" notice; the rest is a banner. */
function splitError(error: unknown): { fields: FieldErrors; other: unknown } {
  if (error instanceof ApiError && error.status === 422 && error.field !== null && FIELDS.includes(error.field)) {
    return { fields: { [error.field]: error.detail }, other: null }
  }
  return { fields: {}, other: isConflict(error) ? null : error }
}

const primary = 'rounded bg-blue-700 px-3 py-1 text-sm text-white hover:bg-blue-800 disabled:opacity-50'
const secondary = 'rounded border border-slate-300 bg-white px-3 py-1 text-sm hover:bg-slate-100 disabled:opacity-50'

const EMPTY: CategoryDraft = { name: '', kind: 'journal', description: '', changeNote: '' }

/** Creates a human category at version 1. The body has no origin: the server sets it. */
export function CreateCategoryForm({ onCreated }: { onCreated: (category: CategoryRow) => void }) {
  const [draft, setDraft] = useState(EMPTY)
  const create = useCreateCategory()
  const { fields, other } = splitError(create.error)
  return (
    <form
      aria-label="Create category"
      className="mt-4 rounded border border-slate-200 bg-white p-4"
      onSubmit={(e) => {
        e.preventDefault()
        create.mutate(
          { name: draft.name.trim(), kind: draft.kind, description: draft.description.trim() },
          {
            onSuccess: (category) => {
              setDraft(EMPTY)
              onCreated(category)
            },
          },
        )
      }}
    >
      <h2 className="font-semibold">New category</h2>
      <div className="mt-2">
        <CategoryFields idPrefix="create" draft={draft} onChange={setDraft} errors={fields} />
      </div>
      <ErrorBanner error={other} />
      <button type="submit" disabled={create.isPending} className={`mt-3 ${primary}`}>
        Create
      </button>
    </form>
  )
}

/**
 * Edits one category under the version the page showed (`expected_version`). Only changed fields are sent. The page
 * keys the form by category id and version, so a reload after a 409 starts it again from the current values.
 */
export function EditCategoryForm({
  category,
  pending,
  error,
  onSubmit,
  onCancel,
}: {
  category: CategoryRow
  pending: boolean
  error: unknown
  onSubmit: (body: CategoryPatch) => void
  onCancel: () => void
}) {
  const [draft, setDraft] = useState<CategoryDraft>({
    name: category.name,
    kind: category.kind as CategoryKind,
    description: category.description,
    changeNote: '',
  })
  const { fields, other } = splitError(error)
  return (
    <form
      aria-label={`Edit ${category.name}`}
      className="rounded border border-slate-300 bg-slate-50 p-4"
      onSubmit={(e) => {
        e.preventDefault()
        const body: CategoryPatch = { expected_version: category.version }
        const name = draft.name.trim()
        const description = draft.description.trim()
        const note = draft.changeNote.trim()
        if (name !== category.name) body.name = name
        if (description !== category.description) body.description = description
        if (draft.kind !== category.kind) body.kind = draft.kind
        if (note) body.change_note = note
        onSubmit(body)
      }}
    >
      <h3 className="font-semibold">
        Edit {category.name} <span className="font-normal text-slate-500">(version {category.version})</span>
      </h3>
      <p className="text-xs text-slate-500">Saving a change creates version {category.version + 1}.</p>
      <div className="mt-2">
        <CategoryFields idPrefix={`edit-${category.id}`} draft={draft} onChange={setDraft} errors={fields} showNote />
      </div>
      <ErrorBanner error={other} />
      <div className="mt-3 flex gap-2">
        <button type="submit" disabled={pending} className={primary}>
          Save
        </button>
        <button type="button" onClick={onCancel} className={secondary}>
          Cancel
        </button>
      </div>
    </form>
  )
}
