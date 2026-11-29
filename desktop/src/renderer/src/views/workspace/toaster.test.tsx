import { act, render, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import {
  resetWorkspacePanelForTests,
  toastPlacement,
  useWorkspacePanel,
} from '~/stores/workspace-panel'
import { PanelAwareToaster } from './toaster'

const state = (open: boolean, dockFrame: number | null, width = 440, expanded = false) => ({
  open,
  dockFrame,
  width,
  expanded,
})

/** The card's bottom gutter (12), its border (1), the footer band (30), then 12 clear. */
const LIFTED = 12 + 1 + 30 + 12

describe('toastPlacement', () => {
  it('keeps toasts at the window’s right edge, lifted over the panel’s footer band', () => {
    expect(toastPlacement(state(true, 1400))).toEqual({ bottom: LIFTED, width: 356 })
    expect(toastPlacement(state(true, 1400, 760))).toEqual({ bottom: LIFTED, width: 356 })
  })

  it('never makes a toast wider than the card leaves room for, so the chat stays uncovered', () => {
    // 340: the card's left edge is 340 from the window's right edge; the
    // toast ends 24 from it and starts 12 inside the card.
    const narrow = toastPlacement(state(true, 1400, 340))!
    expect(narrow.width).toBe(340 - 24 - 12)
    expect(24 + narrow.width).toBeLessThanOrEqual(340 - 12)
    // Conceded to the frame: the width the panel shows, not the preferred one.
    expect(toastPlacement(state(true, 900, 440))!.width).toBe(340 - 36)
  })

  it('leaves toasts where they are when the panel is closed or a sheet', () => {
    expect(toastPlacement(state(false, 1400))).toBeUndefined()
    expect(toastPlacement(state(true, 680))).toBeUndefined()
    expect(toastPlacement(state(true, null))).toBeUndefined()
    expect(toastPlacement(state(true, 1400, 440, true))).toBeUndefined()
  })
})

describe('PanelAwareToaster', () => {
  beforeEach(() => resetWorkspacePanelForTests())
  afterEach(() => {
    toast.dismiss()
  })

  const toaster = () => document.querySelector<HTMLElement>('[data-sonner-toaster]')
  const style = (name: string) => toaster()?.style.getPropertyValue(name)

  it('lifts the toaster at the right edge beside the panel, and puts it back on close', async () => {
    useWorkspacePanel.setState({ open: true, dockFrame: 1400, width: 340 })
    render(<PanelAwareToaster />)
    act(() => {
      toast('Path copied')
    })
    // sonner adds a toast on the next tick.
    await waitFor(() => expect(style('--offset-bottom')).toBe(`${LIFTED}px`))
    // At the window's right edge, where it always is: never over the chat.
    expect(style('--offset-right')).toBe('24px')
    expect(style('--width')).toBe('304px')
    // The app's own toast colours are still there.
    expect(style('--normal-bg')).toBe('var(--popover)')
    act(() => useWorkspacePanel.setState({ open: false }))
    expect(style('--offset-bottom')).toBe('24px')
    expect(style('--offset-right')).toBe('24px')
    expect(style('--width')).toBe('356px')
  })
})
