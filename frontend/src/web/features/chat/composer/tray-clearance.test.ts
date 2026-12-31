import { renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { composerClearance, TRAY_CLEARANCE_VAR, useTrayClearance } from './tray-clearance'

function block(top: number): Element {
  const el = document.createElement('div')
  el.getBoundingClientRect = () => ({ top }) as DOMRect
  return el
}

describe('composerClearance', () => {
  it('is the distance from the composer top to the viewport bottom', () => {
    expect(composerClearance(block(756), 860)).toBe(104)
    expect(composerClearance(block(608.4), 860)).toBe(252)
  })

  it('is never negative (a composer scrolled below the fold)', () => {
    expect(composerClearance(block(900), 860)).toBe(0)
  })
})

describe('useTrayClearance', () => {
  it('counts from the foot of the main area, which the phone’s bar is below', () => {
    const main = document.createElement('main')
    main.id = 'main-content'
    main.getBoundingClientRect = () => ({ bottom: 700 }) as DOMRect
    const composer = block(596) as HTMLElement
    document.body.append(main)
    const { unmount } = renderHook(() => useTrayClearance({ current: composer }))
    const root = document.documentElement.style
    expect(root.getPropertyValue(TRAY_CLEARANCE_VAR)).toBe('104px')
    unmount()
    main.remove()
    expect(root.getPropertyValue(TRAY_CLEARANCE_VAR)).toBe('')
  })
})
