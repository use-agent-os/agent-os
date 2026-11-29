import type { CSSProperties } from 'react'
import { Toaster } from '@/components/ui/sonner'
import { toastPlacement, useWorkspacePanel } from '~/stores/workspace-panel'

/**
 * The app's toaster, clear of the workspace panel's controls: while the
 * panel is beside the chat, toasts stay at the window's right edge, lifted
 * over the panel's footer band and no wider than its card (toastPlacement);
 * closed or a sheet, where they always were.
 */
export function PanelAwareToaster() {
  // Two numbers, not one object: a selector must return a stable value.
  const bottom = useWorkspacePanel((s) => toastPlacement(s)?.bottom)
  const width = useWorkspacePanel((s) => toastPlacement(s)?.width)
  if (bottom === undefined || width === undefined) return <Toaster />
  return <Toaster offset={{ bottom }} style={{ '--width': `${width}px` } as CSSProperties} />
}
