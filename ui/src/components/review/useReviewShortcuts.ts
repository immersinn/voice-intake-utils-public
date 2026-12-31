// SPDX-License-Identifier: AGPL-3.0-or-later
import { useEffect, useRef, useState } from 'react'

export type ShortcutKey = 'a' | 'c' | 'd' | 'j' | 'k'
export type ShortcutHandlers = Partial<Record<ShortcutKey, () => void>>

const KEYS: readonly string[] = ['a', 'c', 'd', 'j', 'k']
/** Holding `j` or `k` keeps moving; holding `a`, `c` or `d` must not repeat a decision. */
const REPEATABLE: readonly string[] = ['j', 'k']

/** True while the key press belongs to a text field (input, textarea, select or contenteditable). */
export function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  if (['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName)) return true
  return target.isContentEditable || target.closest('[contenteditable]:not([contenteditable="false"])') !== null
}

const INTERACTIVE = 'a[href], [role="link"], audio, video, [role="tab"]'

/** True while focus is on something where a letter means something else (link, media element, tab). Buttons are fine. */
export function isInteractiveTarget(target: EventTarget | null): boolean {
  return target instanceof Element && target.closest(INTERACTIVE) !== null
}

const STORAGE_KEY = 'voiceintake.review.shortcuts'

/** The "Keyboard shortcuts" preference: on by default, remembered per browser, and fine without storage. */
export function useShortcutsPreference(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(() => {
    try {
      return window.localStorage.getItem(STORAGE_KEY) !== 'off'
    } catch {
      return true
    }
  })
  const set = (value: boolean) => {
    setOn(value)
    try {
      window.localStorage.setItem(STORAGE_KEY, value ? 'on' : 'off')
    } catch {
      // storage unavailable: the choice holds for this page view only
    }
  }
  return [on, set]
}

/**
 * Window-level single-key shortcuts for the review page, ignored while `enabled` is off or focus is in a text field,
 * on a link, in a media element or on a tab. Focus on a button (a list row, a decision button) does not stop them.
 */
export function useReviewShortcuts(handlers: ShortcutHandlers, enabled: boolean) {
  const latest = useRef(handlers)
  useEffect(() => {
    latest.current = handlers
  })
  useEffect(() => {
    if (!enabled) return
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return
      if (!KEYS.includes(e.key) || (e.repeat && !REPEATABLE.includes(e.key))) return
      if (isTypingTarget(e.target) || isInteractiveTarget(e.target)) return
      const handler = latest.current[e.key as ShortcutKey]
      if (!handler) return
      e.preventDefault()
      handler()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [enabled])
}
