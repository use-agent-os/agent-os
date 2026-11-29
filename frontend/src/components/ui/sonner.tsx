import type * as React from 'react'
import {
  CircleCheckIcon,
  InfoIcon,
  Loader2Icon,
  OctagonXIcon,
  TriangleAlertIcon,
} from 'lucide-react'
import { Toaster as Sonner, type ToasterProps } from 'sonner'

import { useTheme } from '@/stores/theme'

// Upstream shadcn reads the theme from `next-themes`. This app owns its theme
// via the `data-theme` attribute + the zustand `useTheme` store, so we source
// the toast theme from there to keep a single source of truth (documented
// deviation from the vendored component).
const Toaster = ({ style, ...props }: ToasterProps) => {
  const theme = useTheme((s) => s.mode)

  return (
    <Sonner
      theme={theme}
      className="toaster group"
      icons={{
        success: <CircleCheckIcon className="size-4" />,
        info: <InfoIcon className="size-4" />,
        warning: <TriangleAlertIcon className="size-4" />,
        error: <OctagonXIcon className="size-4" />,
        loading: <Loader2Icon className="size-4 animate-spin" />,
      }}
      style={
        {
          '--normal-bg': 'var(--popover)',
          '--normal-text': 'var(--popover-foreground)',
          '--normal-border': 'var(--border)',
          '--border-radius': 'var(--radius)',
          // A caller's own style adds to these rather than replacing them.
          ...style,
        } as React.CSSProperties
      }
      {...props}
    />
  )
}

export { Toaster }
