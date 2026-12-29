import { ArrowUpRight } from 'lucide-react'
import type { ReactNode } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import { ago, githubUrl, readErrorText } from '@/lib/github/logic'
import { approvalFor } from '@/lib/github/words'
import { cn } from '@/lib/utils'
import { Button } from '@/web/components/ui/button'
import { ErrorState } from '@/web/components/ui/states'

// Small pieces the page's sections share.

/** A link that leaves for GitHub; its text alone when *url* is not a page there. */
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
      className={cn('gh-link target', className)}
    >
      {children}
      <ArrowUpRight aria-hidden />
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
      className={cn('gh-when', className)}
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
      size="sm"
      variant="ghost"
      aria-label={loading ? undefined : label}
      aria-disabled={loading || undefined}
      className="gh-older"
      onClick={() => (loading ? undefined : onClick())}
    >
      {loading ? t('webGithub.loadingOlder') : t('webGithub.older')}
    </Button>
  )
}

const APPROVE = 'agentos config reload'
const RESTART = 'agentos gateway restart'
export const APPLY_COMMANDS = [APPROVE, RESTART] as const

/** The setting that decides something, and what makes the gateway use an edit of it. */
export function Setting({ name }: { name: string }) {
  const approval = approvalFor(name)
  return (
    <div className="gh-setting">
      <p>
        <span className="gh-setting-label">{t('webGithub.settingLabel')}</span> <code>{name}</code>
      </p>
      {approval ? (
        <>
          <p>{approval === 'restart' ? t('webGithub.applyRestart') : t('webGithub.applyOnly')}</p>
          <ol role="list">
            {(approval === 'restart' ? APPLY_COMMANDS : [APPROVE]).map((command) => (
              <li key={command}>
                <code>{command}</code>
              </li>
            ))}
          </ol>
        </>
      ) : null}
    </div>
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
    <ErrorState
      title={title}
      message={readErrorText(query.error)}
      onRetry={() => void query.refetch()}
      retrying={query.isFetching}
    />
  )
}
