import { ChevronRight, CircleAlert, Info, TriangleAlert } from 'lucide-react'
import { createContext, useContext } from 'react'
import type * as React from 'react'
import { createPortal } from 'react-dom'
import { cn } from '@/lib/utils'
import { DetailsBody } from '@/web/motion/Details'
import '@/web/styles/settings.css'

// Building blocks every settings section shares. The look lives in
// styles/settings.css (set-* classes); these keep the markup consistent.

/**
 * A designed disclosure: a native `<details>` (so keyboard and screen-reader
 * behaviour stay the browser's) with a rotating chevron and a body that opens
 * and closes (motion/Details.tsx). `variant="card"` makes it its own card.
 */
export function Disclosure({
  summary,
  children,
  variant,
  className,
  bodyClassName,
  ...props
}: Omit<React.ComponentProps<'details'>, 'summary'> & {
  summary: React.ReactNode
  variant?: 'card'
  bodyClassName?: string
}) {
  return (
    <details data-variant={variant} className={cn('set-disclosure', className)} {...props}>
      <summary>
        <ChevronRight className="set-disclosure-chevron" aria-hidden />
        {summary}
      </summary>
      <DetailsBody className={cn('set-disclosure-body pt-2', bodyClassName)}>
        {children}
      </DetailsBody>
    </details>
  )
}

const NOTICE_ICONS = {
  info: Info,
  warn: TriangleAlert,
  danger: CircleAlert,
  ok: Info,
  accent: Info,
  neutral: Info,
}

/** An inline banner: tinted by tone, icon in a soft tile, text, optional actions. */
export function Notice({
  tone = 'info',
  icon,
  actions,
  children,
  className,
  ...props
}: Omit<React.ComponentProps<'div'>, 'children'> & {
  tone?: keyof typeof NOTICE_ICONS
  /** Replaces the tone's default icon. */
  icon?: React.ReactNode
  actions?: React.ReactNode
  children: React.ReactNode
}) {
  const Icon = NOTICE_ICONS[tone]
  return (
    <div data-tone={tone} className={cn('set-notice', className)} {...props}>
      <span className="set-notice-icon" aria-hidden>
        {icon ?? <Icon data-status-icon />}
      </span>
      {/* With actions, the text keeps a readable measure (14rem) and the
          actions wrap onto their own row below it rather than squeezing it. */}
      <div className={cn('min-w-0 flex-1', actions && 'basis-56')}>{children}</div>
      {actions ? <div className="ml-auto flex flex-wrap items-center gap-2">{actions}</div> : null}
    </div>
  )
}

/**
 * The title row of a settings card: icon tile, heading, one line of
 * description, actions on the right. Every card in settings titles itself
 * with this (directly or through SettingsCard), so cards read the same.
 */
export function CardHeader({
  title,
  description,
  actions,
  icon,
  as: Heading = 'h2',
  headingId,
  className,
}: {
  title: React.ReactNode
  description?: React.ReactNode
  actions?: React.ReactNode
  icon?: React.ReactNode
  as?: 'h2' | 'h3'
  headingId?: string
  className?: string
}) {
  return (
    <header
      data-slot="card-header"
      className={cn('mb-1 flex flex-wrap items-start gap-x-3 gap-y-2', className)}
    >
      {icon ? (
        <span
          className="grid size-8 shrink-0 place-items-center rounded-xl bg-soft text-text-muted [&_svg]:size-4"
          aria-hidden
        >
          {icon}
        </span>
      ) : null}
      <div className={cn('min-w-0 flex-1', icon && !description && 'self-center')}>
        <Heading id={headingId} className="set-card-title">
          {title}
        </Heading>
        {description ? (
          <p className="mt-0.5 text-small text-pretty text-text-muted">{description}</p>
        ) : null}
      </div>
      {actions ? <div className="flex flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  )
}

/** A titled settings card: heading, one line of description, actions on the right. */
export function SettingsCard({
  title,
  description,
  actions,
  icon,
  as = 'h2',
  headingId,
  children,
  className,
  ...props
}: Omit<React.ComponentProps<'section'>, 'title'> & {
  title?: React.ReactNode
  description?: React.ReactNode
  actions?: React.ReactNode
  icon?: React.ReactNode
  as?: 'h2' | 'h3'
  headingId?: string
}) {
  return (
    <section className={cn('set-card', className)} {...props}>
      {title ? (
        <CardHeader
          title={title}
          description={description}
          actions={actions}
          icon={icon}
          as={as}
          headingId={headingId}
        />
      ) : null}
      {children}
    </section>
  )
}

/** The page header's action slot, provided by the settings page around a section. */
export const SectionActionsSlot = createContext<HTMLElement | null>(null)

/**
 * A section's page-level actions (Refresh, Add …). They render in the page
 * header, top right, on every section, so the same action is always in the
 * same place. Outside the settings page (a section rendered on its own) they
 * render where they stand.
 */
export function SectionActions({ children }: { children: React.ReactNode }) {
  const slot = useContext(SectionActionsSlot)
  if (!slot) return <div className="mb-4 flex flex-wrap items-center gap-2">{children}</div>
  return createPortal(children, slot)
}
