// SPDX-License-Identifier: AGPL-3.0-or-later
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { useBulkAccept } from '../../api/review'
import { BulkAccept } from './BulkAccept'

type Bulk = ReturnType<typeof useBulkAccept>

const idleBulk = (mutate = vi.fn()) =>
  ({ mutate, reset: vi.fn(), isPending: false, isSuccess: false, isError: false }) as unknown as Bulk

describe('BulkAccept', () => {
  it('sends the batch shown when it was clicked, although polling replaced the list meanwhile', async () => {
    const mutate = vi.fn()
    const bulk = idleBulk(mutate)
    let confirming = false
    const onConfirmingChange = (c: boolean) => {
      confirming = c
    }
    const view = (ids: string[]) => (
      <BulkAccept ids={ids} bulk={bulk} disabled={false} confirming={confirming} onConfirmingChange={onConfirmingChange} />
    )
    const { rerender } = render(view(['a', 'b']))
    await userEvent.click(screen.getByRole('button', { name: 'Accept all shown' }))
    // the queue refreshed while the confirmation is open: two other items, the same count
    rerender(view(['c', 'd']))
    expect(screen.getByRole('group', { name: 'Confirm bulk accept' })).toHaveTextContent('Accept the 2 shown')
    await userEvent.click(screen.getByRole('button', { name: 'Confirm accept all' }))
    expect(mutate).toHaveBeenCalledTimes(1)
    expect(mutate.mock.calls[0][0]).toEqual(['a', 'b'])
  })

  it('is disabled while a single decision is pending', () => {
    render(<BulkAccept ids={['a']} bulk={idleBulk()} disabled confirming={false} onConfirmingChange={() => {}} />)
    expect(screen.getByRole('button', { name: 'Accept all shown' })).toBeDisabled()
  })
})
