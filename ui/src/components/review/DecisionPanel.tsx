// SPDX-License-Identifier: AGPL-3.0-or-later
import { useId, useRef, useState } from 'react'
import { ApiError, isConflict } from '../../api/client'
import { KINDS, NOTE_MAX_LENGTH } from '../../api/review'
import type { CategoryKind, CategoryRow, DecisionInput, ReviewAction, ReviewItemRow } from '../../api/review'
import { ErrorBanner } from '../ErrorBanner'
import { useReviewShortcuts } from './useReviewShortcuts'

const BUTTON = 'rounded border border-slate-300 bg-white px-2 py-1 text-sm hover:bg-slate-100 disabled:opacity-50'
const PRIMARY =
  'rounded border border-slate-900 bg-slate-900 px-2 py-1 text-sm text-white hover:bg-slate-700 disabled:opacity-50'
const FIELD = 'rounded border border-slate-300 bg-white p-1 text-sm'

const asKind = (value: string | undefined): CategoryKind => KINDS.find((k) => k === value) ?? 'journal'

function FieldError({ id, message }: { id: string; message: string | null }) {
  if (!message) return null
  return (
    <p id={id} role="alert" className="mt-1 text-sm text-red-700">
      {message}
    </p>
  )
}

function CategoryOptions({ categories }: { categories: CategoryRow[] }) {
  return (
    <>
      <option value="">Choose a category…</option>
      {categories.map((c) => (
        <option key={c.id} value={c.id}>
          {c.name}
        </option>
      ))}
    </>
  )
}

/**
 * The decision controls for one item. The parent keys it by item (and by decision), so the note, the transcript-problem
 * box and the forms start empty for every item. Owns the single-key shortcuts, which need this state.
 */
export function DecisionPanel({
  row,
  categories,
  busy,
  error,
  shortcutsEnabled,
  onDecide,
  onNavigate,
}: {
  row: ReviewItemRow
  categories: CategoryRow[]
  busy: boolean
  error: unknown
  shortcutsEnabled: boolean
  onDecide: (body: DecisionInput) => void
  onNavigate: (delta: 1 | -1) => void
}) {
  const ids = useId()
  const proposal = row.proposed_category
  const isNew = row.bucket === 'new'
  const [note, setNote] = useState('')
  const [issue, setIssue] = useState(false)
  const [changeTo, setChangeTo] = useState('')
  const [rejectTo, setRejectTo] = useState('')
  const [name, setName] = useState(proposal?.name ?? '')
  const [kind, setKind] = useState<CategoryKind>(asKind(proposal?.kind))
  const [description, setDescription] = useState(proposal?.description ?? '')
  const [lastAction, setLastAction] = useState<ReviewAction | null>(null)
  const changeSelect = useRef<HTMLSelectElement>(null)

  const submit = (body: Omit<DecisionInput, 'transcript_issue' | 'note'>) => {
    setLastAction(body.action)
    onDecide({ ...body, transcript_issue: issue, note: note.trim() || null })
  }
  const canAccept = !busy && row.best_category_id !== null
  const accept = () => canAccept && submit({ action: 'accept' })
  const discard = () => !busy && submit({ action: 'discard' })

  useReviewShortcuts(
    {
      a: accept,
      c: () => changeSelect.current?.focus(),
      d: discard,
      j: () => !busy && onNavigate(1),
      k: () => !busy && onNavigate(-1),
    },
    shortcutsEnabled,
  )

  // Inline messages go next to the field the error names; anything else (409 aside) is a banner.
  const apiError = error instanceof ApiError ? error : null
  const on = (...fields: string[]) => (apiError?.field && fields.includes(apiError.field) ? apiError.detail : null)
  const picker = on('category_id')
  const shown = {
    note: on('note'),
    change: lastAction === 'change' ? picker : null,
    reject: lastAction === 'reject_new' ? picker : null,
    name: on('name'),
    kind: on('kind'),
    description: on('description'),
  }
  const inline = Object.values(shown).some(Boolean)
  const describedBy = (message: string | null, id: string) => (message ? id : undefined)

  return (
    <section aria-label="Decision" className="mt-4 rounded border border-slate-200 bg-white p-4">
      <h3 className="font-semibold">Decision</h3>
      {!!error && !isConflict(error) && !inline && <ErrorBanner error={error} />}

      <div className="mt-2">
        <div className="flex items-center gap-2">
          <input
            id={`${ids}-issue`}
            type="checkbox"
            checked={issue}
            aria-describedby={`${ids}-issue-hint`}
            onChange={(e) => setIssue(e.target.checked)}
          />
          <label htmlFor={`${ids}-issue`} className="text-sm">
            Transcript problem
          </label>
        </div>
        <p id={`${ids}-issue-hint`} className="mt-1 text-xs text-slate-500">
          Recorded with your decision: tick it, then Accept, Change or Discard.
        </p>
      </div>
      <div className="mt-2">
        <label htmlFor={`${ids}-note`} className="block text-sm">
          Note
        </label>
        <textarea
          id={`${ids}-note`}
          className={`${FIELD} w-full`}
          rows={2}
          maxLength={NOTE_MAX_LENGTH}
          value={note}
          aria-invalid={shown.note ? true : undefined}
          aria-describedby={describedBy(shown.note, `${ids}-note-error`)}
          onChange={(e) => setNote(e.target.value)}
        />
        <div className="text-xs text-slate-500">
          {note.length}/{NOTE_MAX_LENGTH}
        </div>
        <FieldError id={`${ids}-note-error`} message={shown.note} />
      </div>

      <div role="group" aria-label="Actions" className="mt-3 flex flex-wrap items-center gap-2">
        <button type="button" aria-keyshortcuts="a" disabled={!canAccept} onClick={accept} className={PRIMARY}>
          Accept
        </button>
        <label htmlFor={`${ids}-change`} className="text-sm">
          Change to category
        </label>
        <select
          id={`${ids}-change`}
          ref={changeSelect}
          className={FIELD}
          aria-keyshortcuts="c"
          aria-invalid={shown.change ? true : undefined}
          aria-describedby={describedBy(shown.change, `${ids}-change-error`)}
          value={changeTo}
          onChange={(e) => setChangeTo(e.target.value)}
        >
          <CategoryOptions categories={categories} />
        </select>
        <button
          type="button"
          disabled={busy || changeTo === ''}
          onClick={() => submit({ action: 'change', category_id: changeTo })}
          className={BUTTON}
        >
          Change
        </button>
        <button type="button" aria-keyshortcuts="d" disabled={busy} onClick={discard} className={BUTTON}>
          Discard
        </button>
      </div>
      <FieldError id={`${ids}-change-error`} message={shown.change} />

      {isNew && (
        <>
          <div className="mt-3 flex flex-wrap items-center gap-2">
            <label htmlFor={`${ids}-reject`} className="text-sm">
              Use existing category instead
            </label>
            <select
              id={`${ids}-reject`}
              className={FIELD}
              aria-invalid={shown.reject ? true : undefined}
              aria-describedby={describedBy(shown.reject, `${ids}-reject-error`)}
              value={rejectTo}
              onChange={(e) => setRejectTo(e.target.value)}
            >
              <CategoryOptions categories={categories} />
            </select>
            <button
              type="button"
              disabled={busy || rejectTo === ''}
              onClick={() => submit({ action: 'reject_new', category_id: rejectTo })}
              className={BUTTON}
            >
              Reject new
            </button>
          </div>
          <FieldError id={`${ids}-reject-error`} message={shown.reject} />

          <form
            aria-label="Accept new category"
            className="mt-3 rounded border border-slate-200 p-3"
            onSubmit={(e) => {
              e.preventDefault()
              if (!busy) submit({ action: 'accept_new', new_category: { name, kind, description } })
            }}
          >
            <div className="grid grid-cols-[10rem_1fr] items-start gap-x-2 gap-y-2 text-sm">
              <label htmlFor={`${ids}-name`}>New category name</label>
              <div>
                <input
                  id={`${ids}-name`}
                  className={`${FIELD} w-full`}
                  value={name}
                  aria-invalid={shown.name ? true : undefined}
                  aria-describedby={describedBy(shown.name, `${ids}-name-error`)}
                  onChange={(e) => setName(e.target.value)}
                />
                <FieldError id={`${ids}-name-error`} message={shown.name} />
              </div>
              <label htmlFor={`${ids}-kind`}>New category kind</label>
              <div>
                <select
                  id={`${ids}-kind`}
                  className={FIELD}
                  value={kind}
                  aria-invalid={shown.kind ? true : undefined}
                  aria-describedby={describedBy(shown.kind, `${ids}-kind-error`)}
                  onChange={(e) => setKind(asKind(e.target.value))}
                >
                  {KINDS.map((k) => (
                    <option key={k} value={k}>
                      {k}
                    </option>
                  ))}
                </select>
                <FieldError id={`${ids}-kind-error`} message={shown.kind} />
              </div>
              <label htmlFor={`${ids}-description`}>New category description</label>
              <div>
                <textarea
                  id={`${ids}-description`}
                  className={`${FIELD} w-full`}
                  rows={2}
                  value={description}
                  aria-invalid={shown.description ? true : undefined}
                  aria-describedby={describedBy(shown.description, `${ids}-description-error`)}
                  onChange={(e) => setDescription(e.target.value)}
                />
                <FieldError id={`${ids}-description-error`} message={shown.description} />
              </div>
            </div>
            <button type="submit" disabled={busy} className={`${PRIMARY} mt-2`}>
              Accept new
            </button>
          </form>
        </>
      )}
    </section>
  )
}
