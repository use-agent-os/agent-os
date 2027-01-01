import { forwardRef, type ComponentProps, type ReactElement } from 'react'
import { Link, useLocation } from 'react-router'
import { cn } from '@/lib/utils'
import { buttonVariants } from '@/web/components/ui/button'
import { SimpleTooltip } from '@/web/components/ui/tooltip'
import { Mark } from '@/web/motion/Mark'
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
 * Where the user is. The rail and the phone's bar each have their own: with one name the
 * mark would fly from one to the other when a phone is turned.
 */
export const RailMark = ({ of = 'rail' }: { of?: 'rail' | 'phone-bar' }) => (
  <Mark of={of} className="rail-mark" />
)

/**
 * An icon link of the rail or the phone's bar, marked while its page is open
 * (`current` overrides that). A plain-string className (not NavLink's function
 * form) so it survives Radix `Slot` merging when wrapped in a tooltip trigger.
 */
export const RailLink = forwardRef<
  HTMLAnchorElement,
  ComponentProps<typeof Link> & { to: string; current?: boolean; menu?: 'rail' | 'phone-bar' }
>(function RailLink({ to, current, menu, className, children, ...props }, ref) {
  const { pathname } = useLocation()
  const here = current ?? atPath(pathname, to)
  return (
    <Link
      ref={ref}
      to={to}
      aria-current={here ? 'page' : undefined}
      className={cn(buttonVariants({ variant: 'ghost', size: 'icon' }), 'rail-item', className)}
      {...props}
    >
      {here ? <RailMark of={menu} /> : null}
      {children}
    </Link>
  )
})
