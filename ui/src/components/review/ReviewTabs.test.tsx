// SPDX-License-Identifier: AGPL-3.0-or-later
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { describe, expect, it, vi } from 'vitest'
import type { Bucket } from '../../api/review'
import { ReviewTabs } from './ReviewTabs'

function Harness({ locked = false, onChange = vi.fn() }: { locked?: boolean; onChange?: (b: Bucket) => void }) {
  const [active, setActive] = useState<Bucket>('high')
  return (
    <>
      <button type="button">before</button>
      <ReviewTabs
        active={active}
        summary={undefined}
        locked={locked}
        onChange={(b) => {
          onChange(b)
          if (!locked) setActive(b)
        }}
      />
      <button type="button">after</button>
    </>
  )
}

const tab = (name: RegExp) => screen.getByRole('tab', { name })

describe('ReviewTabs keyboard (WAI-ARIA tabs pattern)', () => {
  it('has one tab stop: Tab goes from the selected tab straight past the others', async () => {
    render(<Harness />)
    await userEvent.click(screen.getByRole('button', { name: 'before' }))
    await userEvent.tab()
    expect(tab(/High/)).toHaveFocus()
    expect(tab(/Low/)).toHaveAttribute('tabindex', '-1')
    await userEvent.tab()
    expect(screen.getByRole('button', { name: 'after' })).toHaveFocus()
  })

  it('moves and selects with the arrows, wrapping, and jumps with Home and End', async () => {
    render(<Harness />)
    await userEvent.click(tab(/High/))
    await userEvent.keyboard('{ArrowRight}')
    expect(tab(/Low/)).toHaveFocus()
    expect(tab(/Low/)).toHaveAttribute('aria-selected', 'true')
    await userEvent.keyboard('{ArrowRight}{ArrowRight}')
    expect(tab(/High/)).toHaveFocus()
    await userEvent.keyboard('{ArrowLeft}')
    expect(tab(/New/)).toHaveAttribute('aria-selected', 'true')
    await userEvent.keyboard('{Home}')
    expect(tab(/High/)).toHaveAttribute('aria-selected', 'true')
    await userEvent.keyboard('{End}')
    expect(tab(/New/)).toHaveFocus()
  })

  it('does not change the queue while a decision is in flight', async () => {
    const onChange = vi.fn()
    render(<Harness locked onChange={onChange} />)
    tab(/High/).focus()
    await userEvent.keyboard('{ArrowRight}{End}')
    expect(onChange).not.toHaveBeenCalled()
    expect(tab(/High/)).toHaveAttribute('aria-selected', 'true')
  })
})
