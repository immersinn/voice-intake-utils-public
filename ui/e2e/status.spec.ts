// SPDX-License-Identifier: AGPL-3.0-or-later
import { expect, test } from '@playwright/test'
import { getJson, type Stats } from './helpers'

test('status page: the tagging card equals pipeline_stages.tagging from /api/stats', async ({ page, request }) => {
  await page.goto('/')
  const value = page.getByTestId('count-tagging').locator('div').nth(1)
  // Wait for the card to show a number (not the dash it shows while loading), then read the API.
  await expect(value).toHaveText(/^\d+$/)
  const stats = await getJson<Stats>(request, '/api/stats')
  expect(stats.pipeline_stages).toHaveProperty('tagging')
  await expect(value).toHaveText(String(stats.pipeline_stages.tagging))
})
