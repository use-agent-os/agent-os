import { Toaster } from '@/components/ui/sonner'
import { toastRightOffset, useWorkspacePanel } from '~/stores/workspace-panel'

/**
 * The app's toaster, kept off the workspace panel: while the panel is beside
 * the chat, toasts sit at the chat column's bottom-right (toastRightOffset);
 * closed or a sheet, where they always were.
 */
export function PanelAwareToaster() {
  const right = useWorkspacePanel(toastRightOffset)
  return <Toaster offset={right === undefined ? undefined : { right }} />
}
