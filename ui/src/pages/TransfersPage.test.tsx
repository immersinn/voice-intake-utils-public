// SPDX-License-Identifier: AGPL-3.0-or-later
import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ID1, RUN1, run, runDetail } from '../test/fixtures'
import { mockFetch } from '../test/mockFetch'
import { renderAt } from '../test/render'
import { TRANSFER_COMMAND } from './TransfersPage'

afterEach(() => vi.unstubAllGlobals())

describe('TransfersPage', () => {
  it('lists runs, shows the command, expands items with recording links', async () => {
    const m = mockFetch({
      'GET /api/config': { body: { JAEGER_URL: 'http://j' } },
      'GET /api/transfers': { body: { items: [run()] } },
      [`GET /api/transfers/${RUN1}`]: { body: runDetail() },
    })
    renderAt('/transfers')
    const row = await screen.findByTestId('run-row')
    expect(within(row).getByTestId('chip-partial')).toBeInTheDocument()
    expect(row).toHaveTextContent('archive failed 1')
    expect(await within(row).findByRole('link', { name: 'trace' })).toHaveAttribute('href', 'http://j/trace/tr1')
    expect(screen.getByText(TRANSFER_COMMAND)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /transfer now/i })).toBeNull()
    expect(m.count('GET', `/api/transfers/${RUN1}`)).toBe(0)

    await userEvent.click(row)
    const link = await screen.findByRole('link', { name: 'REC001.mp3' })
    expect(link).toHaveAttribute('href', `/recordings/${ID1}`)
    expect(screen.getByText('archive_error: read-only')).toBeInTheDocument()
    expect(screen.getByTestId('chip-archive_failed')).toBeInTheDocument()
  })

  it('copies the command', async () => {
    mockFetch({ 'GET /api/config': { body: {} }, 'GET /api/transfers': { body: { items: [] } } })
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    renderAt('/transfers')
    expect(await screen.findByText('No transfer runs yet.')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Copy command' }))
    expect(writeText).toHaveBeenCalledWith(TRANSFER_COMMAND)
    expect(screen.getByRole('button', { name: 'Copied' })).toBeInTheDocument()
  })

  it('copy failure: rejected writeText shows a failure notice, not Copied', async () => {
    mockFetch({ 'GET /api/config': { body: {} }, 'GET /api/transfers': { body: { items: [] } } })
    const writeText = vi.fn().mockRejectedValue(new Error('denied'))
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    renderAt('/transfers')
    await screen.findByText('No transfer runs yet.')
    await userEvent.click(screen.getByRole('button', { name: 'Copy command' }))
    expect(await screen.findByText(/Copy failed/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Copied' })).toBeNull()
    expect(screen.getByText(TRANSFER_COMMAND)).toBeInTheDocument()
  })

  it('copy failure: missing clipboard shows a failure notice', async () => {
    mockFetch({ 'GET /api/config': { body: {} }, 'GET /api/transfers': { body: { items: [] } } })
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    renderAt('/transfers')
    await screen.findByText('No transfer runs yet.')
    await userEvent.click(screen.getByRole('button', { name: 'Copy command' }))
    expect(await screen.findByText(/Copy failed/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Copied' })).toBeNull()
  })

  it('expands a run from the keyboard via the toggle button', async () => {
    mockFetch({
      'GET /api/config': { body: {} },
      'GET /api/transfers': { body: { items: [run()] } },
      [`GET /api/transfers/${RUN1}`]: { body: runDetail() },
    })
    renderAt('/transfers')
    const btn = await screen.findByRole('button', { name: `Show files for run ${RUN1}` })
    expect(btn).toHaveAttribute('aria-expanded', 'false')
    await userEvent.tab()
    btn.focus()
    expect(btn).toHaveFocus()
    await userEvent.keyboard('{Enter}')
    expect(await screen.findByRole('link', { name: 'REC001.mp3' })).toBeInTheDocument()
    expect(btn).toHaveAttribute('aria-expanded', 'true')
    await userEvent.keyboard(' ')
    expect(btn).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('link', { name: 'REC001.mp3' })).toBeNull()
  })

  it('shows an error banner and item errors', async () => {
    mockFetch({
      'GET /api/config': { body: {} },
      'GET /api/transfers': { body: { items: [run({ trace_id: null })] } },
      [`GET /api/transfers/${RUN1}`]: { status: 404, body: { code: 'not_found', message: 'transfer run not found', field: null } },
    })
    renderAt('/transfers')
    await userEvent.click(await screen.findByTestId('run-row'))
    expect(await screen.findByRole('alert')).toHaveTextContent('not_found: transfer run not found')
  })

  it('shows an empty item list', async () => {
    mockFetch({
      'GET /api/config': { body: {} },
      'GET /api/transfers': { body: { items: [run()] } },
      [`GET /api/transfers/${RUN1}`]: { body: runDetail({ items: [] }) },
    })
    renderAt('/transfers')
    await userEvent.click(await screen.findByTestId('run-row'))
    expect(await screen.findByText('No files in this run.')).toBeInTheDocument()
  })
})
