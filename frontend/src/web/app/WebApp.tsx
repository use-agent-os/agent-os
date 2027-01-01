import { useEffect } from 'react'
import { createBrowserRouter, RouterProvider } from 'react-router'
import { AppProviders } from '@/app/providers'
import { controlBasePath } from '@/lib/control-base'
import { useApprovalSurface } from '@/services/approval-monitor'
import { initPreferences } from '@/stores/preferences'
import { TooltipProvider } from '@/web/components/ui/tooltip'
import { MotionProvider } from '@/web/motion/MotionProvider'
import { ShortcutOverviewHost } from '@/web/features/palette/overview-host'
import { Shell } from '@/web/shell/Shell'
import { RouteErrorBoundary } from './RouteErrorBoundary'
import { webRouteChildren } from './routes'

/** The route tree: the shell layout around every route (D5). */
export const webRoutes = [
  {
    path: '/',
    element: <Shell />,
    errorElement: <RouteErrorBoundary />,
    children: webRouteChildren,
  },
]

export function createWebRouter(basename: string = controlBasePath()) {
  return createBrowserRouter(webRoutes, { basename })
}

/** The rebuilt web console: the kept providers composed around the new router. */
export function WebApp({ router }: { router: ReturnType<typeof createWebRouter> }) {
  // Apply the saved text size (and re-read the other preferences) at boot.
  useEffect(() => initPreferences(), [])
  // Every route is in the shell, whose approval tray (and the open chat's
  // dock) shows and announces each approval: no toast says it again, not
  // even for the first list, which can land before the shell is drawn.
  useApprovalSurface()
  return (
    <AppProviders shortcutHelp={ShortcutOverviewHost}>
      <MotionProvider>
        <TooltipProvider>
          <RouterProvider router={router} />
        </TooltipProvider>
      </MotionProvider>
    </AppProviders>
  )
}
