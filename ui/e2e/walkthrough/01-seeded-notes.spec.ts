// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from '@playwright/test'
import {
  fact,
  formatTimestamp,
  getJson,
  sameInstant,
  type Stats,
  type TranscriptDetail,
  watchApiErrors,
} from '../helpers'
import { BUCKETS, LABEL, NOTES, bucketOf, detailOf, percent, queue, recordings, summary, tab } from './support'

// UAT M1 (transfer, status page), M2 (transcripts on the detail page) and M3 step 1 (the three queues) for the
// synthetic notes the walkthrough seeded. Nothing is decided here.

test.describe.configure({ mode: 'serial' })

test('M1 transfer: every synthetic note is a recording, archived, in its folder, with its recorded time and duration', async ({
  request,
}) => {
  const rows = await recordings(request)
  expect(rows, 'one recording per synthetic note').toHaveLength(NOTES.length)
  for (const note of NOTES) {
    const [folder, name] = note.file.split('/')
    const row = rows.find((r) => r.original_name === name)
    expect(row, `${name} was transferred`).toBeDefined()
    if (!row) continue
    expect(row.source_folder, `${name} folder`).toBe(folder)
    expect(row.transfer_state, `${name} transfer state`).toBe('archived')
    expect(row.pipeline_stage, `${name} was transcribed and tagged`).toBe('tagged')
    // The stack runs in UTC; the file name is YYMMDD_HHMM.
    const m = /^(\d\d)(\d\d)(\d\d)_(\d\d)(\d\d)/.exec(name)
    expect(m, `${name} is a YYMMDD_HHMM name`).not.toBeNull()
    const expected = `20${m?.[1]}-${m?.[2]}-${m?.[3]}T${m?.[4]}:${m?.[5]}:00Z`
    expect(sameInstant(row.recorded_at, expected), `${name} recorded_at ${row.recorded_at} is ${expected}`).toBe(true)
    expect(row.duration_s ?? Number.NaN, `${name} duration`).toBeCloseTo(note.duration_s, 1)
  }
})

test('M1 status page: the cards equal /api/stats and add up to the notes; the folder filter and the rows agree', async ({
  page,
  request,
}) => {
  const problems = watchApiErrors(page)
  await page.goto('/')
  await expect(page.getByTestId('count-tagged').locator('div').nth(1)).toHaveText(/^\d+$/)
  const stats = await getJson<Stats>(request, '/api/stats')
  const total = Object.values(stats.pipeline_stages).reduce((a, b) => a + b, 0)
  expect(total, 'pipeline stages add up to the notes').toBe(NOTES.length)
  expect(stats.pipeline_stages.tagged, 'every note is tagged and waiting for review').toBe(NOTES.length)
  for (const stage of ['transferred', 'transcribed', 'tagging', 'tagged', 'reviewed', 'discarded']) {
    await expect(page.getByTestId(`count-${stage}`).locator('div').nth(1), `${stage} card`).toHaveText(
      String(stats.pipeline_stages[stage]),
    )
  }
  await expect(page.getByTestId('count-archive pending').locator('div').nth(1)).toHaveText(
    String(stats.transfer_states.archive_pending),
  )
  await expect(page.getByTestId('count-failed').locator('div').nth(1)).toHaveText('0')
  await expect(page.getByText('No failures.')).toBeVisible()

  await expect(page.getByTestId('recording-row')).toHaveCount(NOTES.length)
  const inIdeas = NOTES.filter((n) => n.file.startsWith('Ideas/')).length
  await page.getByLabel('Folder').fill('Ideas')
  await expect(page.getByTestId('recording-row')).toHaveCount(inIdeas)
  await expect(page.getByTestId('recording-row').first()).toContainText('Ideas')
  expect(problems, 'page errors and failed API calls').toEqual([])
})

test('M2 detail page: the transcript of every note shows its fixture text, segments and timestamps', async ({
  page,
  request,
}) => {
  const problems = watchApiErrors(page)
  for (const note of NOTES) {
    const name = note.file.split('/')[1]
    await test.step(name, async () => {
      const detail = await detailOf(request, name)
      const done = detail.transcripts.find((t) => t.status === 'done')
      expect(done, `${name} has a done transcript`).toBeDefined()
      const transcript = await getJson<TranscriptDetail>(request, `/api/transcripts/${done?.id}`)
      expect(transcript.segments.map((s) => s.text), `${name} stored segments are the fixture text`).toEqual(note.text)

      await page.goto(`/recordings/${detail.id}`)
      await expect(page.getByRole('heading', { level: 1 })).toHaveText(name)
      const panel = page.getByRole('region', { name: 'Transcript', exact: true })
      await expect(fact(panel, 'Engine')).toHaveText('fake')
      const items = panel.getByRole('list', { name: 'Segments' }).getByRole('listitem')
      await expect(items).toHaveCount(note.text.length)
      await expect(items).toHaveText(transcript.segments.map((s) => `${formatTimestamp(s.start)}${s.text}`))
      await expect(page.locator('audio')).toHaveAttribute('src', `/api/recordings/${detail.id}/audio`)
    })
  }
  expect(problems, 'page errors and failed API calls').toEqual([])
})

test('M3 step 1 review queues: each tab holds the notes of its bucket, and an item shows what the user checks', async ({
  page,
  request,
}) => {
  const problems = watchApiErrors(page)
  const sum = await summary(request)
  await page.goto('/review')
  for (const bucket of BUCKETS) {
    const expected = NOTES.filter((n) => bucketOf(n) === bucket)
    expect(expected.length, `${bucket} has notes in the fixtures`).toBeGreaterThan(0)
    expect(sum.pending[bucket], `${bucket} pending in the API`).toBe(expected.length)
    await expect(tab(page, bucket), `${bucket} tab count`).toHaveText(
      new RegExp(`^${LABEL[bucket]}\\s+${expected.length}(\\s|$)`),
    )
    expect(sum.flagged[bucket], `${bucket} flagged before any category edit`).toBe(0)
  }

  for (const bucket of BUCKETS) {
    await test.step(`${bucket} queue: the first item`, async () => {
      await tab(page, bucket).click()
      const items = (await queue(request, bucket)).items
      const first = items[0]
      const note = NOTES.find((n) => n.file.endsWith(`/${first.original_name}`))
      expect(note, `${first.original_name} is a synthetic note`).toBeDefined()
      if (!note) return
      await page.getByRole('list', { name: 'Review items' }).getByRole('listitem').first().getByRole('button').click()
      const item = page.getByRole('article', { name: 'Review item' })
      await expect(item.getByRole('heading', { level: 2 })).toHaveText(first.original_name)
      await expect(item.getByTestId(`chip-${bucket}`)).toBeVisible()
      await expect(fact(item, 'Suggested category')).toContainText(`${note.classification.best} (v1)`)
      await expect(fact(item, 'Confidence')).toHaveText(percent(note.classification.confidence))
      await expect(fact(item, 'Folder')).toHaveText(note.file.split('/')[0])
      await expect(fact(item, 'Current assignment')).toHaveText('none')
      await expect(item.getByRole('region', { name: 'Rationale' })).toContainText(note.classification.rationale)
      await expect(item.locator('blockquote')).toHaveText(note.text.join(' '))
      if (note.classification.proposal) {
        await expect(fact(item, 'Proposed new category')).toContainText(note.classification.proposal.name)
      }
      const alternatives = item.getByRole('region', { name: 'Alternatives' })
      for (const alt of note.classification.alternatives) {
        await expect(alternatives).toContainText(`${alt.category} (${percent(alt.confidence)})`)
      }
      await expect(item.getByRole('link', { name: 'Full transcript' })).toHaveAttribute(
        'href',
        new RegExp(`^/api/transcripts/.+/markdown$`),
      )
      await expect(item.locator('audio')).toHaveAttribute('src', /\/audio/)
      await expect(item.getByRole('link', { name: 'Recording detail' })).toBeVisible()
    })
  }
  expect(problems, 'page errors and failed API calls').toEqual([])
})
