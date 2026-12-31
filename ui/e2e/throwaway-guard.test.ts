// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, it } from 'vitest'
import { assertThrowawayTarget, publishedHostPorts } from './throwaway-guard'

const ports =
  (...p: string[]) =>
  () =>
    new Set(p)
const HOW = 'run them with make walkthrough'
const WALK = 'voiceintake-walk'

describe('assertThrowawayTarget', () => {
  it('accepts a URL whose port the named project publishes', () => {
    expect(() => assertThrowawayTarget(WALK, 'http://127.0.0.1:20080', HOW, ports('20080'))).not.toThrow()
  })

  it('refuses a throwaway name paired with a live UI on a non-default port', () => {
    // the live stack moved to 18080 (VI_PORT_UI): a name check and a fixed port list would let this through
    expect(() => assertThrowawayTarget(WALK, 'http://127.0.0.1:18080', HOW, ports('20080'))).toThrow(
      /port 18080 is not published by the ui container of project 'voiceintake-walk'/,
    )
  })

  it('refuses when the project has no ui container', () => {
    expect(() => assertThrowawayTarget(WALK, 'http://127.0.0.1:20080', HOW, ports())).toThrow(/its ports: none/)
  })

  it.each(['', 'voiceintake', 'voiceintake_old'])('refuses the live project name %j', (stack) => {
    expect(() => assertThrowawayTarget(stack, 'http://127.0.0.1:20080', HOW, ports('20080'))).toThrow(/never/)
  })

  it.each(['http://127.0.0.1:8080', 'http://LOCALHOST:8080/review', 'http://127.0.0.1', 'not a url'])(
    'refuses %j before asking docker',
    (url) => {
      const lookup = () => {
        throw new Error('must not be called')
      }
      expect(() => assertThrowawayTarget(WALK, url, HOW, lookup)).toThrow(/refusing E2E_BASE_URL/)
    },
  )

  it('refuses when docker cannot be asked', () => {
    const lookup = () => {
      throw new Error('docker: not found')
    }
    expect(() => assertThrowawayTarget(WALK, 'http://127.0.0.1:20080', HOW, lookup)).toThrow(/cannot confirm/)
  })
})

describe('publishedHostPorts', () => {
  it('reads every host port of a docker ps Ports value', () => {
    expect(publishedHostPorts('127.0.0.1:20080->8080/tcp, [::1]:20081->8080/tcp')).toEqual(new Set(['20080', '20081']))
    expect(publishedHostPorts('8080/tcp')).toEqual(new Set())
  })
})
