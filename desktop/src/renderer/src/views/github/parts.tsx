import { ArrowUpRight } from 'lucide-react'
import type { ReactNode } from 'react'
import { t as tShared } from '@/i18n'
import '@/i18n/en/webGithub'
import { ago, githubUrl, readErrorText } from '@/lib/github/logic'
import { Shown } from '@/lib/github/marks'
import { APPLY_COMMANDS, RELOAD } from '@/lib/github/setup-example'
import { approvalFor } from '@/lib/github/words'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'
import { cn } from '~/lib/utils'
import { Banner, CommandChip } from '~/views/workspace/parts'

// Small pieces the sections of the GitHub page share.

/**
 * A title or a name somebody else wrote: one line of plain text, with a mark for
 * each character that shows nothing or turns the text around.
 */
export function Untrusted({ children }: { children: string }) {
  return (
    <bdi>
      <Shown name>{children.trim()}</Shown>
    </bdi>
  )
}

/** A link that leaves for GitHub; nothing at all when *url* is not a page there. */
export function GitHubLink({
  url,
  label,
  className,
  children,
}: {
  url: string | null | undefined
  /** Accessible name; it starts with the visible text. */
  label?: string
  className?: string
  children: ReactNode
}) {
  const href = githubUrl(url)
  if (!href) return null
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={label}
      className={cn('ghv-link', className)}
    >
      {children}
      <ArrowUpRight size={12} strokeWidth={2} aria-hidden />
    </a>
  )
}

/** When something happened, relative, with the full date on hover. */
export function When({ at, now, className }: { at: number; now: number; className?: string }) {
  const date = new Date(at)
  const known = !Number.isNaN(date.getTime())
  return (
    <time
      dateTime={known ? date.toISOString() : undefined}
      title={known ? date.toLocaleString() : undefined}
      className={cn('ghv-when', className)}
    >
      {ago(at, now)}
    </time>
  )
}

export function Older({
  label,
  loading,
  onClick,
}: {
  /** Accessible name; it starts with the visible text. */
  label?: string
  loading: boolean
  onClick: () => void
}) {
  return (
    // Not disabled while it loads: focus would be lost with it.
    <Button
      variant="ghost"
      aria-label={loading ? undefined : label}
      aria-disabled={loading || undefined}
      className="ghv-older"
      onClick={() => (loading ? undefined : onClick())}
    >
      {loading ? tShared('webGithub.loadingOlder') : tShared('webGithub.older')}
    </Button>
  )
}

/** The setting that decides something, and what makes the gateway use an edit of it. */
export function Setting({ name }: { name: string }) {
  const approval = approvalFor(name)
  return (
    <div className="ghv-setting">
      <p>
        <span className="ghv-muted">{tShared('webGithub.settingLabel')}</span> <code>{name}</code>
      </p>
      {approval ? (
        <>
          <p>
            {approval === 'restart'
              ? tShared('webGithub.applyRestart')
              : tShared('webGithub.applyOnly')}
          </p>
          <Commands lines={approval === 'restart' ? APPLY_COMMANDS : [RELOAD]} />
        </>
      ) : null}
    </div>
  )
}

/** Commands to run one after the other, each with its own copy button. */
export function Commands({ lines }: { lines: readonly string[] }) {
  return (
    <ol role="list" className="ghv-commands">
      {lines.map((command) => (
        <li key={command}>
          <CommandChip command={command} />
        </li>
      ))}
    </ol>
  )
}

/** A failed read; what was read before stays on screen under it. */
export function ReadError({
  title,
  query,
}: {
  title: string
  query: { error: unknown; isFetching: boolean; refetch: () => Promise<unknown> }
}) {
  return (
    <Banner
      tone="danger"
      text={`${title}.`}
      rest={readErrorText(query.error)}
      action={{
        label: t('github.tryAgain'),
        onClick: () => (query.isFetching ? undefined : void query.refetch()),
      }}
    />
  )
}
