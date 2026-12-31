// SPDX-License-Identifier: AGPL-3.0-or-later
import type { CategoryEditResult, CategoryRow, CategoryVersionRow } from '../api/categories'

export const JOURNAL_ID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
export const ARTICLE_ID = 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb'
export const PROJECT_ID = 'cccccccc-cccc-4ccc-8ccc-cccccccccccc'

export const category = (over: Partial<CategoryRow> = {}): CategoryRow => ({
  id: JOURNAL_ID,
  name: 'Journal',
  kind: 'journal',
  description: 'Personal reflections and daily notes',
  origin: 'seed',
  active: true,
  version: 2,
  created_at: '2026-03-01T10:00:00',
  updated_at: '2026-03-02T10:00:00',
  usage_count: 4,
  flagged_count: 0,
  ...over,
})

/** The three seed categories: Journal at v2 with 4 recordings, Article at v1, VoiceIntake inactive at v3. */
export const categoryRows = (): CategoryRow[] => [
  category(),
  category({
    id: ARTICLE_ID,
    name: 'Article',
    kind: 'article',
    description: 'Ideas for long-form writing',
    version: 1,
    usage_count: 0,
  }),
  category({
    id: PROJECT_ID,
    name: 'VoiceIntake',
    kind: 'project',
    description: 'Notes about this project',
    origin: 'human',
    active: false,
    version: 3,
    usage_count: 2,
  }),
]

export const versionRow = (over: Partial<CategoryVersionRow> = {}): CategoryVersionRow => ({
  category_id: JOURNAL_ID,
  version: 1,
  name: 'Journal',
  kind: 'journal',
  description: 'Personal reflections',
  active: true,
  change_note: null,
  edited_by: 'seed',
  edited_at: '2026-03-01T10:00:00',
  ...over,
})

/**
 * Journal's history. v2 rewrites the description, v3 deactivates, v4 renames and changes the kind, so any two versions
 * differ in a known set of fields.
 */
export const journalVersions = (): CategoryVersionRow[] => [
  versionRow(),
  versionRow({
    version: 2,
    description: 'Personal reflections and daily notes',
    change_note: 'broader description',
    edited_by: 'immersinn',
    edited_at: '2026-03-02T10:00:00',
  }),
  versionRow({
    version: 3,
    description: 'Personal reflections and daily notes',
    active: false,
    edited_by: 'immersinn',
    edited_at: '2026-03-03T10:00:00',
  }),
  versionRow({
    version: 4,
    name: 'Diary',
    kind: 'project',
    description: 'Personal reflections and daily notes',
    active: false,
    change_note: 'renamed',
    edited_by: 'immersinn',
    edited_at: '2026-03-04T10:00:00',
  }),
]

export const editResult = (over: Partial<CategoryEditResult> = {}): CategoryEditResult => ({
  category: category({ version: 3 }),
  changed: true,
  flagged: 0,
  ...over,
})
