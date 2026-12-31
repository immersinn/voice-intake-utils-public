// SPDX-License-Identifier: AGPL-3.0-or-later
import { existsSync, readFileSync, renameSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, test } from '@playwright/test'
import { getJson, watchApiErrors, type Stats, type TranscriptDetail } from '../helpers'
import {
  article,
  awaitReview,
  decision,
  detailOf,
  openQueue,
  psqlRows,
  queue,
  recordings,
  rows,
  selectItem,
  stackScript,
  until,
} from './support'

// Re-transcription after a model switch (adopt-fluid-speech-pro task 7.1). The fake engine has two identities: the
// fixtures file the stack mounts says `model_version` 0 (the default) until this spec rewrites it to 2 and restarts the
// worker, which builds its engine at start (the api and the `vi` container read the file on every request and command).
// Three notes of tests/fixtures/walkthrough/retranscribe.json are seeded here, not at the start, so the counts the earlier
// specs check stay as they are: one is accepted before the switch, two stay pending. `vi transcribe --outdated` then
// re-transcribes every non-discarded recording of the stack, the earlier notes too; the checks name the three notes and
// ask only for what holds for every note (one pending suggestion per recording). It runs after 08, which leaves the worker
// running, and needs nothing from it.

test.describe.configure({ mode: 'serial' })

const REVIEWED = '261110_0800.wav'
const PENDING = ['261110_1245.wav', '261110_1710.wav']
const THREE = [REVIEWED, ...PENDING]
const DRAIN_TIMEOUT = 240_000

const work = (): string => {
  const dir = process.env.WALKTHROUGH_WORK ?? ''
  if (!dir) throw new Error('re-transcription spec: WALKTHROUGH_WORK is not set (run it through deploy/walkthrough.sh)')
  return dir
}
const dataRoot = (): string => {
  const dir = process.env.VI_LIVE_DATA_ROOT ?? ''
  if (!dir) throw new Error('re-transcription spec: VI_LIVE_DATA_ROOT is not set (run it through deploy/walkthrough.sh)')
  return dir
}

/** The identity of the fake engine: the top-level `model_version` of the fixtures file, replaced by rename. */
function setIdentity(modelVersion: string): void {
  const file = join(work(), 'fixtures', 'fixtures.json')
  const fixtures = JSON.parse(readFileSync(file, 'utf8')) as Record<string, unknown>
  fixtures.model_version = modelVersion
  // A rename, so the api, the cli and the worker never read a half-written file.
  const next = `${file}.new`
  writeFileSync(next, JSON.stringify(fixtures, null, 2) + '\n')
  renameSync(next, file)
}

const workerHealth = async (request: import('@playwright/test').APIRequestContext) =>
  (await getJson<{ worker: { state: string; stt_state: string | null; stt_model_version: string | null } | null }>(
    request,
    '/api/health',
  )).worker

const idle = async (request: import('@playwright/test').APIRequestContext) =>
  (await getJson<Stats>(request, '/api/stats')).active_jobs === 0

test('identity 1: three new notes are transcribed and tagged, and one is accepted', async ({ page, request }) => {
  test.setTimeout(DRAIN_TIMEOUT + 60_000)
  const problems = watchApiErrors(page)
  stackScript('seed', '--tree', join(work(), 'device-retranscribe'))
  await until(
    'the three notes are tagged under identity 1',
    async () => (await recordings(request)).filter((r) => THREE.includes(r.original_name)),
    (found) => found.length === 3 && found.every((r) => r.pipeline_stage === 'tagged'),
    DRAIN_TIMEOUT,
  )
  await until('the queue is idle', () => idle(request), (ok) => ok)
  for (const name of THREE) {
    const d = await detailOf(request, name)
    expect(d.transcripts, `${name} has one transcript`).toHaveLength(1)
    expect(d.transcripts[0]).toMatchObject({ version: 1, status: 'done', model_name: 'fake' })
    // the summary in the recording detail has no model_version; the transcript detail does
    const t1 = await getJson<TranscriptDetail>(request, `/api/transcripts/${d.transcripts[0].id}`)
    expect(t1.model_version, `${name} is transcribed with identity 1`).toBe('0')
    expect(d.suggestions.filter((s) => s.status === 'pending'), `${name} has one pending suggestion`).toHaveLength(1)
  }

  await openQueue(page, 'high')
  await selectItem(page, request, 'high', REVIEWED)
  await decision(page).getByRole('button', { name: 'Accept', exact: true }).click()
  const review = await awaitReview(request, REVIEWED)
  expect(review.action).toBe('accept')
  const reviewed = await detailOf(request, REVIEWED)
  expect(reviewed.assignment?.category_name).toBe('Journal')
  expect(reviewed.suggestions.filter((s) => s.status === 'pending'), 'the accepted note has nothing pending').toHaveLength(0)
  for (const name of PENDING) {
    expect((await detailOf(request, name)).suggestions.filter((s) => s.status === 'pending')).toHaveLength(1)
  }
  expect(problems, 'page errors and failed API calls').toEqual([])
})

test('the model switches: identity 2 in the fixtures file, then the worker restarts with it', async ({ request }) => {
  test.setTimeout(240_000)
  expect((await workerHealth(request))?.stt_model_version, 'the worker started with identity 1').toBe('0')
  setIdentity('2')
  stackScript('compose', 'restart', 'worker')
  await until(
    'the worker reports identity 2 and is ready',
    () => workerHealth(request),
    (w) => w?.state === 'ok' && w.stt_state === 'ready' && w.stt_model_version === '2',
    180_000,
  )
})

test('vi transcribe --outdated queues every non-discarded recording, and a second run queues nothing', async ({
  request,
}) => {
  const all = await recordings(request)
  const eligible = all.filter((r) => !r.discarded_at && ['verified', 'archived'].includes(r.status))
  const discarded = all.filter((r) => r.discarded_at)
  expect(eligible.length, 'the three notes and the earlier ones are eligible').toBeGreaterThanOrEqual(THREE.length)
  expect(discarded.length, 'the walkthrough left a note discarded').toBeGreaterThan(0)

  const first = stackScript('cli', 'transcribe', '--outdated')
  expect(first).toContain(`queued ${eligible.length} recording(s)`)
  expect(first, 'it reports the discarded ones as skipped').toMatch(new RegExp(`${discarded.length}[^\\n]*discarded`))
  // Every recording is queued, running or already done now, none is outdated and unqueued: nothing more to queue.
  const second = stackScript('cli', 'transcribe', '--outdated')
  expect(second).toContain('queued 0 recording(s)')
})

test('after the queue drains each note has version 2 done with identity 2 and version 1 superseded with its files', async ({
  request,
}) => {
  test.setTimeout(DRAIN_TIMEOUT + 60_000)
  await until(
    'every note has a pending suggestion on its version 2 transcript and no job is active',
    async () => {
      if (!(await idle(request))) return false
      for (const name of THREE) {
        const d = await detailOf(request, name)
        const done = d.transcripts.find((t) => t.status === 'done')
        const pending = d.suggestions.find((s) => s.status === 'pending')
        if (done?.version !== 2 || pending?.transcript_id !== done.id) return false
      }
      return true
    },
    (ok) => ok,
    DRAIN_TIMEOUT,
  )

  for (const name of THREE) {
    const d = await detailOf(request, name)
    const byVersion = [...d.transcripts].sort((a, b) => a.version - b.version)
    expect(byVersion.map((t) => [t.version, t.status]), `${name} transcripts`).toEqual([
      [1, 'superseded'],
      [2, 'done'],
    ])
    expect(byVersion.map((t) => t.model_name)).toEqual(['fake', 'fake'])
    expect(d.done_transcript_id).toBe(byVersion[1].id)

    // The files: the replaced transcript is kept under _superseded/, the new one is at the usual place.
    const folder = join(dataRoot(), 'transcriptions')
    for (const suffix of ['md', 'json']) {
      expect(existsSync(join(folder, '_superseded', `${d.id}.v1.${suffix}`)), `${name} _superseded v1 .${suffix}`).toBe(true)
      expect(existsSync(join(folder, `${d.id}.${suffix}`)), `${name} current .${suffix}`).toBe(true)
    }
    const v1 = await getJson<TranscriptDetail>(request, `/api/transcripts/${byVersion[0].id}`)
    expect(v1.model_version, `${name} version 1 keeps identity 1`).toBe('0')
    expect(v1.md_path, 'the superseded row points at the kept copy').toMatch(new RegExp(`_superseded/${d.id}\\.v1\\.md$`))
    const v2 = await getJson<TranscriptDetail>(request, `/api/transcripts/${byVersion[1].id}`)
    expect(v2.model_version, `${name} version 2 has identity 2`).toBe('2')
    expect(v2.md_path).toMatch(new RegExp(`${d.id}\\.md$`))
    expect(v2.md_path).not.toContain('_superseded')

    // The reason is not in the API: read it from the stack's own database.
    expect(d.id, 'a UUID, safe to put in the query').toMatch(/^[0-9a-f-]{36}$/)
    expect(
      psqlRows(`SELECT supersede_reason FROM transcripts WHERE recording_id = '${d.id}' AND version = 1`),
      `${name} supersede reason`,
    ).toEqual(['model switch: fake 0 -> fake 2'])
    expect(
      psqlRows(`SELECT count(*) FROM transcripts WHERE recording_id = '${d.id}' AND supersede_reason IS NOT NULL`),
    ).toEqual(['1'])
  }
})

test('the review queue lists each re-transcribed note once, and the reviewed note is flagged already reviewed', async ({
  page,
  request,
}) => {
  const problems = watchApiErrors(page)
  // One pending suggestion per recording in the three queues together, for every note of the stack.
  const items = (await Promise.all((['high', 'low', 'new'] as const).map(async (b) => (await queue(request, b)).items))).flat()
  const ids = items.map((i) => i.recording_id)
  expect(new Set(ids).size, 'no recording is listed twice').toBe(ids.length)
  for (const name of THREE) {
    const matches = items.filter((i) => i.original_name === name)
    expect(matches, `${name} is listed once`).toHaveLength(1)
    const d = await detailOf(request, name)
    expect(matches[0].id, 'with the one pending suggestion').toBe(d.pending_suggestion_id)
    expect(matches[0].already_reviewed, `${name} already reviewed`).toBe(name === REVIEWED)
  }
  const old = (await detailOf(request, PENDING[0])).suggestions
  expect(old.map((s) => s.status).sort(), 'the old suggestion of a pending note is superseded').toEqual(['pending', 'superseded'])

  await openQueue(page, 'high')
  // A row shows category, date, folder and confidence, not the file name: the three notes are the `Retake` folder's rows.
  await expect(rows(page).filter({ hasText: 'Retake' }), 'the three re-transcribed notes, once each').toHaveCount(3)
  await expect(rows(page)).toHaveCount((await queue(request, 'high')).items.length)
  await selectItem(page, request, 'high', REVIEWED)
  await expect(article(page).getByRole('list', { name: 'Flags' })).toContainText('already reviewed as Journal')
  // The decision on the old suggestion stays in place: the assignment is unchanged until the reviewer decides again.
  expect((await detailOf(request, REVIEWED)).assignment?.category_name).toBe('Journal')
  for (const name of PENDING) {
    await selectItem(page, request, 'high', name)
    await expect(article(page).getByRole('list', { name: 'Flags' })).toHaveCount(0)
  }
  expect(problems, 'page errors and failed API calls').toEqual([])
})
