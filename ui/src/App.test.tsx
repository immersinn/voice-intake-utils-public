// SPDX-License-Identifier: AGPL-3.0-or-later
import { screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { categoryRows } from './test/categoryFixtures'
import { stats } from './test/fixtures'
import { mockFetch } from './test/mockFetch'
import { categories, itemList, reviewSummary } from './test/reviewFixtures'
import { renderAt } from './test/render'

afterEach(() => vi.unstubAllGlobals())

describe('App', () => {
  it('renders nav links and the Status page at /', async () => {
    mockFetch({
      'GET /api/config': { body: {} },
      'GET /api/stats': { body: stats() },
      'GET /api/recordings': { body: { items: [], total: 0 } },
    })
    renderAt('/')
    expect(await screen.findByRole('heading', { name: 'Status' })).toBeInTheDocument()
    for (const name of ['Status', 'Transfers', 'Review', 'Categories']) {
      expect(screen.getByRole('link', { name })).toBeInTheDocument()
    }
    expect(await screen.findByText('No recordings match.')).toBeInTheDocument()
  })

  it('renders the Review page at /review', async () => {
    const api = mockFetch({
      'GET /api/review/summary': { body: reviewSummary() },
      'GET /api/review/items': { body: itemList([]) },
      'GET /api/categories': { body: categories() },
    })
    renderAt('/review')
    expect(await screen.findByRole('heading', { name: 'Review' })).toBeInTheDocument()
    await waitFor(() => expect(api.count('GET', '/api/review/items')).toBeGreaterThan(0))
    expect(screen.queryByText(/Coming in milestone/)).not.toBeInTheDocument()
  })

  it('renders the Categories page at /categories', async () => {
    mockFetch({ 'GET /api/categories': { body: { items: categoryRows() } } })
    renderAt('/categories')
    expect(await screen.findByRole('heading', { name: 'Categories' })).toBeInTheDocument()
    expect(await screen.findByText('Journal')).toBeInTheDocument()
  })
})
