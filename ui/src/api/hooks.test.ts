// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from 'vitest'
import { pollIntervalMs } from './hooks'

describe('pollIntervalMs', () => {
  it('uses UI_POLL_S while jobs are active', () => {
    expect(pollIntervalMs({ UI_POLL_S: 2 }, { active_jobs: 1 })).toBe(2000)
  })
  it('backs off to 30 s when idle', () => {
    expect(pollIntervalMs({ UI_POLL_S: 2 }, { active_jobs: 0 })).toBe(30000)
  })
  it('defaults to 5 s before config or stats load', () => {
    expect(pollIntervalMs(undefined, undefined)).toBe(5000)
    expect(pollIntervalMs({}, { active_jobs: 3 })).toBe(5000)
    expect(pollIntervalMs({ UI_POLL_S: 'x' }, undefined)).toBe(5000)
  })
})
