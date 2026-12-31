// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test, type Locator, type Page } from '@playwright/test'
import {
  TAGGED_STAGES,
  categoryLabel,
  fact,
  getJson,
  listRecordings,
  percent,
  routeProbe,
  watchApiErrors,
  type Bucket,
  type RecordingDetail,
  type ReviewItemDetail,
  type ReviewItemList,
  type ReviewQueueSummary,
} from './helpers'

// UAT M3 against the live stack and the data the tag jobs produced. READ-ONLY: these checks open the review page and
// the recording pages and compare them with the API. They click tabs and list items only; they never use a decision,
// "transcript problem", note, bulk accept, re-tag or un-discard control (and press no key: `a`, `c` and `d` are
// shortcuts that decide). The user makes the decisions; the Python live suite checks their result afterwards.

const m3 = await routeProbe('/api/review/summary')
const BUCKETS: Bucket[] = ['high', 'low', 'new']
const LABELS: Record<Bucket, string> = { high: 'High', low: 'Low', new: 'New' }
const tab = (page: Page, bucket: Bucket): Locator => page.getByRole('tab', { name: new RegExp(`^${LABELS[bucket]}\\b`) })

test.describe('review page against the API', () => {
  test.skip(!m3.available, m3.reason)

  test('each tab count equals pending in GET /api/review/summary', async ({ page, request }) => {
    const problems = watchApiErrors(page)
    await page.goto('/review')
    const summary = await getJson<ReviewQueueSummary>(request, '/api/review/summary')
    for (const bucket of BUCKETS) {
      // The tab reads "High 5", plus " 2 flagged" when some of its items have an edited category.
      await expect(tab(page, bucket), `${bucket} tab`).toHaveText(
        new RegExp(`^${LABELS[bucket]}\\s+${summary.pending[bucket]}(\\s|$)`),
      )
    }
    expect(problems, 'uncaught page errors and failed API calls while the page was open').toEqual([])
  })

  for (const bucket of BUCKETS) {
    test(`${LABELS[bucket]} tab: the first item shows its category, confidence and excerpt, and its audio answers`, async ({
      page,
      request,
    }) => {
      const queue = await getJson<ReviewItemList>(request, `/api/review/items?bucket=${bucket}&limit=200`)
      test.skip(queue.items.length === 0, `nothing pending in the ${bucket} queue`)
      const first = queue.items[0]
      const detail = await getJson<ReviewItemDetail>(request, `/api/review/items/${first.id}`)
      expect(detail.excerpt, 'the transcript file behind the excerpt is readable').not.toBeNull()
      expect(detail.bucket).toBe(bucket)

      const problems = watchApiErrors(page)
      await page.goto('/review')
      await tab(page, bucket).click()
      await expect(tab(page, bucket)).toHaveAttribute('aria-selected', 'true')
      // The list: all pending items of the bucket (the page shows the first page of them), the first one selectable.
      await expect(page.getByText(/^Showing \d+ of \d+$/)).toHaveText(new RegExp(`^Showing \\d+ of ${queue.total}$`))
      const row = page.getByRole('list', { name: 'Review items' }).getByRole('listitem').first()
      const title = first.proposed_category && bucket === 'new' ? `New: ${first.proposed_category.name}` : first.best_category_name
      await expect(row).toContainText(title ?? '')
      await row.getByRole('button').click()

      const item = page.getByRole('article', { name: 'Review item' })
      await expect(item.getByRole('heading', { level: 2 })).toHaveText(detail.original_name)
      await expect(item.getByTestId(`chip-${bucket}`)).toBeVisible()
      await test.step('category (and the proposal of a new one), confidence', async () => {
        await expect(fact(item, 'Suggested category')).toContainText(
          `${detail.best_category_name} (v${detail.best_category_version})`,
        )
        if (detail.proposed_category) {
          await expect(fact(item, 'Proposed new category')).toContainText(detail.proposed_category.name)
        }
        await expect(fact(item, 'Confidence')).toHaveText(percent(detail.confidence))
      })
      await test.step('the excerpt is what the API says the classifier saw', async () => {
        await expect(item.locator('blockquote')).toHaveText(detail.excerpt ?? '')
      })
      await test.step('the audio element points at the recording and the API serves audio', async () => {
        const audio = item.getByLabel('Recording audio')
        await expect(audio).toHaveAttribute('src', detail.audio_url)
        const response = await request.get(detail.audio_url, { headers: { Range: 'bytes=0-1023' } })
        expect([200, 206], `GET ${detail.audio_url}`).toContain(response.status())
        expect(response.headers()['content-type'], 'audio content type').toMatch(/^audio\//)
      })
      await test.step('decision panel: one action group with Accept, Change and Discard, and the checkbox hint (nothing is clicked)', async () => {
        const panel = page.getByRole('region', { name: 'Decision' })
        const actions = panel.getByRole('group', { name: 'Actions' })
        await expect(actions.getByRole('button', { name: 'Accept', exact: true })).toBeVisible()
        await expect(actions.getByRole('button', { name: 'Change', exact: true })).toBeVisible()
        await expect(actions.getByRole('button', { name: 'Discard', exact: true })).toBeVisible()
        await expect(actions.getByRole('combobox', { name: 'Change to category' })).toBeVisible()
        await expect(panel.getByRole('checkbox', { name: 'Transcript problem' })).toHaveAccessibleDescription(
          'Recorded with your decision: tick it, then Accept, Change or Discard.',
        )
      })
      expect(problems, 'uncaught page errors and failed API calls while the page was open').toEqual([])
    })
  }
})

// One test per recording that has been tagged: the recording page shows its suggestions, reviews and assignment.
const tagged = m3.available ? (await listRecordings()).filter((r) => TAGGED_STAGES.includes(r.pipeline_stage)) : []

test.describe('recording detail page: suggestions, reviews and assignment against the API', () => {
  if (tagged.length === 0) {
    test('a tagged recording', () => {
      test.skip(true, m3.available ? 'no recording is tagged yet; let the tag jobs run first' : m3.reason)
    })
  }

  for (const row of tagged) {
    test(`${row.original_name} (${row.id})`, async ({ page, request }) => {
      const detail = await getJson<RecordingDetail>(request, `/api/recordings/${row.id}`)
      expect(detail.suggestions.length, 'the tagged recording lists a suggestion').toBeGreaterThan(0)

      const problems = watchApiErrors(page)
      await page.goto(`/recordings/${row.id}`)
      await expect(page.getByRole('heading', { level: 1 })).toHaveText(detail.original_name)
      await expect(page.getByTestId(`chip-${detail.pipeline_stage}`).first()).toBeVisible()

      await test.step('suggestions: bucket, best category and version, confidence, status, proposal', async () => {
        const rows = page.getByRole('table', { name: 'Suggestions' }).getByTestId('suggestion-row')
        await expect(rows).toHaveCount(detail.suggestions.length)
        for (const [i, s] of detail.suggestions.entries()) {
          const cells = rows.nth(i).locator('td')
          await expect(cells.nth(1), `suggestion ${s.id} bucket`).toHaveText(s.bucket ?? '–')
          await expect(cells.nth(2), `suggestion ${s.id} category`).toHaveText(
            categoryLabel(s.best_category_name, s.best_category_version),
          )
          await expect(cells.nth(3), `suggestion ${s.id} confidence`).toHaveText(percent(s.confidence))
          await expect(rows.nth(i).getByTestId(`chip-${s.status}`)).toBeVisible()
          if (s.proposed_category) await expect(cells.nth(5)).toContainText(s.proposed_category.name)
        }
      })

      await test.step('reviews: action, final category and version, method, transcript problem, note', async () => {
        if (detail.reviews.length === 0) {
          await expect(page.getByRole('region', { name: 'Reviews', exact: true })).toContainText('No reviews yet.')
          return
        }
        const rows = page.getByRole('table', { name: 'Reviews' }).getByTestId('review-row')
        await expect(rows).toHaveCount(detail.reviews.length)
        for (const [i, review] of detail.reviews.entries()) {
          const cells = rows.nth(i).locator('td')
          // an un-discarded recording's discard review reads "discard (undone <date>)" (task 9.6)
          await expect(cells.nth(1), `review ${review.id} action`).toHaveText(
            review.action === 'discard' && review.undone_at
              ? /^discard \(undone .+\)$/
              : review.action.replaceAll('_', ' '),
          )
          await expect(cells.nth(2), `review ${review.id} final category`).toHaveText(
            categoryLabel(review.final_category_name, review.final_category_version),
          )
          await expect(cells.nth(3)).toHaveText(review.method ?? '–')
          await expect(cells.nth(4)).toHaveText(review.transcript_issue ? 'yes' : '–')
          await expect(cells.nth(5)).toHaveText(review.note ?? '–')
        }
      })

      await test.step('assignment (a discard has none; the page offers un-discard, which is not used)', async () => {
        const section = page.getByRole('region', { name: 'Assignment', exact: true })
        const assignment = detail.assignment
        if (assignment) {
          await expect(section).toContainText(
            `${assignment.category_name ?? assignment.category_id} (v${assignment.category_version})`,
          )
        } else {
          await expect(section).toContainText('Not assigned to a category.')
        }
        if (detail.discarded_at) await expect(page.getByRole('button', { name: 'Un-discard' })).toBeVisible()
      })
      expect(problems, 'uncaught page errors and failed API calls while the page was open').toEqual([])
    })
  }
})
