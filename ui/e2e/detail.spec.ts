// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test, type Locator, type Page } from '@playwright/test'
import {
  fact,
  formatDuration,
  formatTimestamp,
  getJson,
  getText,
  listRecordings,
  markdownSegmentLines,
  parseFrontMatter,
  processingText,
  rtfText,
  sameInstant,
  type RecordingDetail,
  type TranscriptDetail,
} from './helpers'

// One bundled test per recording that has a `done` transcript (UAT M2 steps 3, 4 and 5). Each opens the detail page and
// compares everything it shows with the transcript's Markdown front matter and with the API: the header, the transcript
// panel (engine, model, model version, language, recorded, duration, RTF, processing time, created), the segments, the
// seek behaviour, the Markdown link and the "Other versions" list. The data is live, so the tests only read.

const recordings = (await listRecordings()).filter((r) => r.done_transcript_id != null)

test.describe('recording detail page against the transcript front matter', () => {
  if (recordings.length === 0) {
    test('a recording with a done transcript', () => {
      test.skip(true, 'no recording has a done transcript yet; transcribe one first (make compose-up, then vi transcribe)')
    })
  }

  for (const row of recordings) {
    test(`${row.original_name} (${row.id})`, async ({ page, request }) => {
      // --- Expected values: the API, and the Markdown file the transcript's link serves. ---------------------------
      const detail = await getJson<RecordingDetail>(request, `/api/recordings/${row.id}`)
      // The page shows the first `done` transcript of the list (newest version first).
      const current = detail.transcripts.find((t) => t.status === 'done')
      expect(current, 'the recording lists a done transcript').toBeDefined()
      if (!current) return
      expect(detail.done_transcript_id, 'the list row and the detail agree on the done transcript').toBe(current.id)
      const transcript = await getJson<TranscriptDetail>(request, `/api/transcripts/${current.id}`)
      const markdownPath = `/api/transcripts/${current.id}/markdown`
      const markdown = await getText(request, markdownPath)
      const fm = parseFrontMatter(markdown)
      const mdLines = markdownSegmentLines(markdown)
      const segments = transcript.segments
      const duration = fm.duration_s as number

      await test.step('the front matter, the API detail and the segment sidecar agree', () => {
        expect(fm.recording_id).toBe(row.id)
        expect(fm.original_name).toBe(detail.original_name)
        expect(fm.device_path).toBe(detail.device_path)
        expect(sameInstant(fm.recorded_at as string | null, detail.recorded_at)).toBe(true)
        expect(typeof duration).toBe('number')
        expect(duration).toBeCloseTo(detail.duration_s ?? Number.NaN, 3)
        expect(duration).toBeCloseTo(transcript.duration_s ?? Number.NaN, 3)
        expect(fm.engine).toBe(transcript.engine)
        expect(fm.model).toBe(transcript.model_name)
        expect(fm.model_version).toBe(transcript.model_version)
        expect(fm.language).toBe(transcript.language ?? null)
        expect(sameInstant(fm.created_at as string, transcript.created_at)).toBe(true)

        // Speed (UAT step 5): faster than real time, and the three numbers are consistent.
        expect(transcript.rtf, 'RTF is recorded').not.toBeNull()
        expect(transcript.processing_s, 'processing time is recorded').not.toBeNull()
        expect(transcript.rtf ?? Number.NaN, 'RTF < 1').toBeLessThan(1)
        const ratio = (transcript.processing_s ?? Number.NaN) / duration
        expect(Math.abs(ratio - (transcript.rtf ?? Number.NaN)), 'RTF = processing time / duration').toBeLessThan(1e-3)

        // The segments: rising, ending with the recording (a lost final 30 s chunk would end well short).
        expect(segments.length, 'segments in the sidecar').toBeGreaterThan(0)
        expect(mdLines, 'the Markdown body has the sidecar segments').toEqual(
          // the writer puts each segment on one line, collapsing its whitespace (stt/writers.py)
          segments.map((s) => `${formatTimestamp(s.start)}${s.text.split(/\s+/).filter(Boolean).join(' ')}`),
        )
        for (let i = 1; i < segments.length; i++) {
          expect(segments[i].start, `segment ${i} starts after segment ${i - 1}`).toBeGreaterThanOrEqual(
            segments[i - 1].start,
          )
        }
        const last = segments[segments.length - 1]
        expect(last.end, 'the last segment ends within the recording').toBeLessThanOrEqual(duration + 1)
        expect(last.end, 'the last segment ends near the end of the recording').toBeGreaterThanOrEqual(duration - 30)
        if (duration > 60) expect(last.start, 'chunks are stitched to whole-recording time').toBeGreaterThan(30)
      })

      // --- The page. -----------------------------------------------------------------------------------------------
      const problems = watchPage(page)
      await page.goto(`/recordings/${row.id}`)

      await test.step('header: original name, device path, recorded, duration, audio source', async () => {
        await expect(page.getByRole('heading', { level: 1 })).toHaveText(fm.original_name as string)
        const header = page.locator('dl').filter({ hasText: 'Original name' })
        await expect(fact(header, 'Original name')).toHaveText(fm.original_name as string)
        await expect(fact(header, 'Device path')).toHaveText((fm.device_path as string | null) ?? '–')
        await expect(fact(header, 'Recorded')).toHaveText(await localDate(page, fm.recorded_at as string | null))
        await expect(fact(header, 'Duration')).toHaveText(formatDuration(duration))
        await expect(page.locator('audio')).toHaveAttribute('src', `/api/recordings/${row.id}/audio`)
      })

      const panel = page.getByRole('region', { name: 'Transcript', exact: true })

      await test.step('transcript panel: engine, model, language, recorded, duration, RTF, processing time', async () => {
        await expect(panel.getByTestId('chip-done')).toBeVisible()
        await expect(panel).toContainText(`v${current.version}`)
        await expect(fact(panel, 'Engine')).toHaveText((fm.engine as string | null) ?? '–')
        await expect(fact(panel, 'Model')).toHaveText((fm.model as string | null) ?? '–')
        await expect(fact(panel, 'Model version')).toHaveText((fm.model_version as string | null) ?? '–')
        await expect(fact(panel, 'Language')).toHaveText((fm.language as string | null) ?? '–')
        await expect(fact(panel, 'Recorded')).toHaveText(await localDate(page, fm.recorded_at as string | null))
        await expect(fact(panel, 'Duration')).toHaveText(formatDuration(duration))
        await expect(fact(panel, 'RTF')).toHaveText(rtfText(transcript.rtf))
        await expect(fact(panel, 'Processing time')).toHaveText(processingText(transcript.processing_s))
        await expect(fact(panel, 'Created')).toHaveText(await localDate(page, fm.created_at as string | null))
        // The numbers the page shows are the ones that were checked above: RTF below 1, no rounding up to it.
        expect(Number(await fact(panel, 'RTF').innerText()), 'the displayed RTF').toBeLessThan(1)
      })

      await test.step('segments: count, timestamps and text; clicking one seeks the audio', async () => {
        const items = panel.getByRole('list', { name: 'Segments' }).getByRole('listitem')
        await expect(items).toHaveCount(segments.length)
        await expect(items).toHaveText(mdLines)

        const audio = page.locator('audio')
        try {
          // The first segment after 0 s, then the last one (a seek far into the file).
          const firstAfterZero = segments.findIndex((s) => s.start > 0)
          const targets = new Set([firstAfterZero, segments.length - 1].filter((i) => i >= 0))
          for (const index of targets) {
            await seekBySegment(audio, items.nth(index).getByRole('button'), segments[index].start)
          }
        } finally {
          await audio.evaluate((el) => (el as HTMLMediaElement).pause())
        }
      })

      await test.step('markdown link serves the document whose front matter was checked', async () => {
        const link = panel.getByRole('link', { name: 'markdown' }).first()
        await expect(link).toHaveAttribute('href', markdownPath)
        const response = await request.get((await link.getAttribute('href')) ?? '')
        expect(response.status()).toBe(200)
        expect(response.headers()['content-type']).toContain('text/markdown')
        expect(parseFrontMatter(await response.text())).toEqual(fm)
      })

      await test.step('other versions: listed, with a working markdown link where a file exists', async () => {
        const older = detail.transcripts.filter((t) => t.id !== current.id)
        const heading = panel.getByRole('heading', { name: 'Other versions' })
        if (older.length === 0) {
          await expect(heading).toHaveCount(0)
          return
        }
        await expect(heading).toBeVisible()
        const items = heading.locator('xpath=following-sibling::ul[1]').getByRole('listitem')
        await expect(items).toHaveCount(older.length)
        for (const [i, version] of older.entries()) {
          const item = items.nth(i)
          await expect(item).toContainText(`v${version.version}`)
          await expect(item.getByTestId(`chip-${version.status}`)).toBeVisible()
          if (version.engine) await expect(item).toContainText(version.engine)
          if (version.model_name) await expect(item).toContainText(version.model_name)
          const link = item.getByRole('link', { name: 'markdown' })
          if (version.status !== 'done' && version.status !== 'superseded') {
            // a running or failed attempt never wrote a file, so it gets no link
            await expect(link).toHaveCount(0)
            continue
          }
          await expect(link).toHaveAttribute('href', `/api/transcripts/${version.id}/markdown`)
          const response = await request.get((await link.getAttribute('href')) ?? '')
          expect(response.status(), `markdown of v${version.version}`).toBe(200)
          expect((await response.text()).startsWith('---'), 'the older version is a Markdown file with front matter').toBe(
            true,
          )
        }
      })

      expect(problems, 'uncaught page errors and failed API calls while the page was open').toEqual([])
    })
  }
})

/** Page errors and API responses with an error status, collected while the test runs. */
function watchPage(page: Page): string[] {
  const problems: string[] = []
  page.on('pageerror', (error) => problems.push(`page error: ${error.message}`))
  page.on('response', (response) => {
    if (new URL(response.url()).pathname.startsWith('/api/') && response.status() >= 400) {
      problems.push(`${response.status()} ${response.request().method()} ${response.url()}`)
    }
  })
  return problems
}

/** A timestamp as the page formats it (`Date#toLocaleString` in the browser's locale and time zone), or the dash. */
async function localDate(page: Page, iso: string | null): Promise<string> {
  if (!iso) return '–'
  return await page.evaluate((value) => new Date(value).toLocaleString(), iso)
}

/**
 * Click a segment's timestamp and assert the audio element moved there (within 0.5 s). The audio is muted and paused
 * the moment the click starts it, so `currentTime` is read where the seek put it, not where playback has carried it.
 */
async function seekBySegment(audio: Locator, button: Locator, startSeconds: number): Promise<void> {
  const time = () => audio.evaluate((el) => (el as HTMLMediaElement).currentTime)
  await expect
    .poll(() => audio.evaluate((el) => (el as HTMLMediaElement).readyState), { message: 'the audio metadata loads' })
    .toBeGreaterThanOrEqual(1)
  await audio.evaluate((el) => {
    const media = el as HTMLMediaElement
    media.muted = true
    media.addEventListener('play', () => media.pause(), { once: true })
  })
  await button.click()
  // `toBeCloseTo(x, 0)` accepts a difference below 0.5.
  await expect.poll(time, { message: `currentTime after clicking ${formatTimestamp(startSeconds)}` }).toBeCloseTo(startSeconds, 0)
}
