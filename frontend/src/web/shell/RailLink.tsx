import { forwardRef, type ComponentProps, type ReactElement } from 'react'
import { Link, useLocation } from 'react-router'
import { cn } from '@/lib/utils'
import { buttonVariants } from '@/web/components/ui/button'
import { SimpleTooltip } from '@/web/components/ui/tooltip'
import { atPath } from './pages'

/** The name of an item of the rail, beside it on hover and on keyboard focus. */
export function RailTip({ label, children }: { label: string; children: ReactElement }) {
  return (
    <SimpleTooltip label={label} side="right" className="rail-tip">
      {children}
    </SimpleTooltip>
  )
}

/**
 * An icon link of the rail or the phone's bar, marked while its page is open
 * (`current` overrides that). A plain-string className (not NavLink's function
 * form) so it survives Radix `Slot` merging when wrapped in a tooltip trigger.
 * Navigating cross-fades the main area (base.css page transitions).
 */
export const RailLink = forwardRef<
  HTMLAnchorElement,
  ComponentProps<typeof Link> & { to: string; current?: boolean }
>(function RailLink({ to, current, className, ...props }, ref) {
  const { pathname } = useLocation()
  return (
    <Link
      ref={ref}
      to={to}
      viewTransition
      aria-current={(current ?? atPath(pathname, to)) ? 'page' : undefined}
      className={cn(
        buttonVariants({ variant: 'ghost', size: 'icon' }),
        'rail-item relative',
        className,
      )}
      {...props}
    />
  )
})
