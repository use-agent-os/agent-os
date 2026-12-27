import { ArrowUpRight } from 'lucide-react'
import type { ReactNode } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import { cn } from '@/lib/utils'
import { Button } from '@/web/components/ui/button'
import { ErrorState } from '@/web/components/ui/states'
import { ago, githubUrl, readErrorText } from './logic'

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
