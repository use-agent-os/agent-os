import { act, render, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import {
  resetWorkspacePanelForTests,
  toastRightOffset,
  useWorkspacePanel,
} from '~/stores/workspace-panel'
import { PanelAwareToaster } from './toaster'

const state = (open: boolean, dockFrame: number | null, width = 440, expanded = false) => ({
  open,
  dockFrame,
  width,
  expanded,
})

describe('toastRightOffset', () => {
  it('moves toasts to the chat column while the panel is beside it', () => {
    expect(toastRightOffset(state(true, 1400))).toBe(24 + 440)
    // Conceded to the frame: the width the panel shows, not the preferred one.
    expect(toastRightOffset(state(true, 980))).toBe(24 + 420)
  })

  it('leaves toasts where they are when the panel is closed or a sheet', () => {
    expect(toastRightOffset(state(false, 1400))).toBeUndefined()
    expect(toastRightOffset(state(true, 680))).toBeUndefined()
    expect(toastRightOffset(state(true, null))).toBeUndefined()
    expect(toastRightOffset(state(true, 1400, 440, true))).toBeUndefined()
  })
})

describe('PanelAwareToaster', () => {
  beforeEach(() => resetWorkspacePanelForTests())
  afterEach(() => {
    toast.dismiss()
  })

  const offset = () =>
    document
      .querySelector<HTMLElement>('[data-sonner-toaster]')
      ?.style.getPropertyValue('--offset-right')

  it('offsets the toaster by the panel beside the chat, and puts it back on close', async () => {
    useWorkspacePanel.setState({ open: true, dockFrame: 1400, width: 440 })
    render(<PanelAwareToaster />)
    act(() => {
      toast('Path copied')
    })
    // sonner adds a toast on the next tick.
    await waitFor(() => expect(offset()).toBe('464px'))
    act(() => useWorkspacePanel.setState({ open: false }))
    expect(offset()).toBe('24px')
  })
})
