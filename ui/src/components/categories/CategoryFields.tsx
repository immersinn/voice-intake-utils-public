// SPDX-License-Identifier: AGPL-3.0-or-later
import { CATEGORY_KINDS } from '../../api/categories'
import type { CategoryKind } from '../../api/categories'

export type CategoryDraft = { name: string; kind: CategoryKind; description: string; changeNote: string }
export type FieldErrors = Partial<Record<'name' | 'kind' | 'description', string>>

const control = 'mt-1 block w-full rounded border bg-white p-1 text-sm'

function Message({ id, text }: { id: string; text?: string }) {
  if (!text) return null
  return (
    <p id={id} role="alert" className="mt-1 text-xs text-red-700">
      {text}
    </p>
  )
}

/** Name, kind and description (and optionally a change note), each with its own inline error message. */
export function CategoryFields({
  idPrefix,
  draft,
  onChange,
  errors,
  showNote = false,
}: {
  idPrefix: string
  draft: CategoryDraft
  onChange: (draft: CategoryDraft) => void
  errors: FieldErrors
  showNote?: boolean
}) {
  const set = <K extends keyof CategoryDraft>(key: K, value: CategoryDraft[K]) => onChange({ ...draft, [key]: value })
  const attrs = (field: keyof FieldErrors) => ({
    id: `${idPrefix}-${field}`,
    'aria-invalid': errors[field] ? true : undefined,
    'aria-describedby': errors[field] ? `${idPrefix}-${field}-error` : undefined,
    className: `${control} ${errors[field] ? 'border-red-500' : 'border-slate-300'}`,
  })
  return (
    <div className="grid gap-3 md:grid-cols-2">
      <div>
        <label htmlFor={`${idPrefix}-name`} className="text-sm">
          Name
        </label>
        <input type="text" value={draft.name} onChange={(e) => set('name', e.target.value)} {...attrs('name')} />
        <Message id={`${idPrefix}-name-error`} text={errors.name} />
      </div>
      <div>
        <label htmlFor={`${idPrefix}-kind`} className="text-sm">
          Kind
        </label>
        <select value={draft.kind} onChange={(e) => set('kind', e.target.value as CategoryKind)} {...attrs('kind')}>
          {CATEGORY_KINDS.map((k) => (
            <option key={k} value={k}>
              {k}
            </option>
          ))}
        </select>
        <Message id={`${idPrefix}-kind-error`} text={errors.kind} />
      </div>
      <div className="md:col-span-2">
        <label htmlFor={`${idPrefix}-description`} className="text-sm">
          Description
        </label>
        <textarea
          rows={3}
          value={draft.description}
          onChange={(e) => set('description', e.target.value)}
          {...attrs('description')}
        />
        <Message id={`${idPrefix}-description-error`} text={errors.description} />
      </div>
      {showNote && (
        <div className="md:col-span-2">
          <label htmlFor={`${idPrefix}-note`} className="text-sm">
            Change note (optional)
          </label>
          <input
            id={`${idPrefix}-note`}
            type="text"
            className={`${control} border-slate-300`}
            value={draft.changeNote}
            onChange={(e) => set('changeNote', e.target.value)}
          />
        </div>
      )}
    </div>
  )
}
