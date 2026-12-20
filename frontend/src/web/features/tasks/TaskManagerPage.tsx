import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight, Bot, CircleStop, CornerLeftUp, ListChecks } from 'lucide-react'
import { useEffect, useId, useState } from 'react'
import { Link } from 'react-router'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { getLocale, t } from '@/i18n'
import '@/i18n/en/webCommon'
import '@/i18n/en/webTasks'
import { useGatewayMethods } from '@/lib/gateway-methods'
import { formatDuration } from '@/lib/session-panel/duration'
import { retainSessionsSubscription } from '@/lib/session-panel/use-session-children'
import { useNow } from '@/lib/useNow'
import { cn } from '@/lib/utils'
import { StatusGlyph } from '@/views/activity/StatusGlyph'
import { formatCost, formatNum } from '@/views/usage/logic'
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/web/components/ui/alert-dialog'
import { Badge } from '@/web/components/ui/badge'
import { Button } from '@/web/components/ui/button'
import { PageHeader } from '@/web/components/ui/page-header'
import {
  EmptyState,
  ErrorState,
  LoadingRegion,
  Skeleton,
  StaleBadge,
} from '@/web/components/ui/states'
import { Switch } from '@/web/components/ui/switch'
import { PAGE_CLASS, STAT_CARD, STAT_FIGURE, STAT_LABEL } from '@/web/features/home/overview-ui'
import { onSessionsChanged, useDocumentVisible } from '@/web/shell/session-data'
import { sessionKeyToPath } from '@/web/shell/session-url'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import {
  TASKS_QUERY_KEY,
  elapsedMs,
  kindLabel,
  readTasks,
  runningSummary,
  sessionShortName,
  splitTasks,
  statusLabel,
  stopCall,
  stopConfirmBody,
  taskState,
  taskStep,
  taskTitle,
  tasksErrorText,
  tasksParams,
  type TaskRow,
} from './logic'

// Task Manager: every queued and running task across sessions, then what just
// ended (`tasks.active`). The list is read again on `tasks.changed` (work
// queued, started, ended, or a turn entered or left a tool) and on
// `sessions.changed` (a session's totals moved). Elapsed times tick with the
// clock while something runs. Stop calls the method the row names
// (`sessions.abort` with the task id, or `acp.cancel`) after a confirmation
// that says child sessions stop too; there is no other stop path.

const SYSTEM_KEY = 'agentos.tasks.showSystem'

function readShowSystem(): boolean {
  try {
    return localStorage.getItem(SYSTEM_KEY) === '1'
  } catch {
    return false
  }
}

function errorText(error: unknown): string {
  return error instanceof Error ? error.message : String(error ?? '')
}

function clockTime(at: number): string {
  return new Intl.DateTimeFormat(getLocale(), { hour: '2-digit', minute: '2-digit' }).format(
    new Date(at),
  )
}

/** "Running now": how much is running and waiting, and the running sessions' totals. */
function RunningNow({ rows }: { rows: readonly TaskRow[] }) {
  const summary = runningSummary(rows)
  return (
    <section aria-labelledby="tasks-running-now" className="flex flex-col gap-3">
      <h2 id="tasks-running-now" className="text-label font-medium text-text-muted">
        {t('webTasks.runningNow')}
      </h2>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <div className={STAT_CARD} data-stat="running">
          <span className={STAT_LABEL}>{t('webTasks.statusRunning')}</span>
          <span className={STAT_FIGURE}>{summary.running}</span>
        </div>
        <div className={STAT_CARD} data-stat="queued">
          <span className={STAT_LABEL}>{t('webTasks.statusQueued')}</span>
          <span className={STAT_FIGURE}>{summary.queued}</span>
        </div>
        <div className={STAT_CARD} data-stat="tokens" title={t('webTasks.runningUsageHint')}>
          <span className={STAT_LABEL}>{t('webTasks.runningTokens')}</span>
          <span className={STAT_FIGURE}>{formatNum(summary.totalTokens)}</span>
        </div>
        <div className={STAT_CARD} data-stat="cost" title={t('webTasks.runningUsageHint')}>
          <span className={STAT_LABEL}>{t('webTasks.runningCost')}</span>
          <span className={STAT_FIGURE}>{formatCost(summary.costUsd, { decimals: 2 })}</span>
        </div>
      </div>
      <p className="text-small text-text-muted">{t('webTasks.runningUsageHint')}</p>
    </section>
  )
}

function TaskItem({
  row,
  now,
  onStop,
  stopping,
}: {
  row: TaskRow
  now: number
  onStop: (row: TaskRow) => void
  stopping: boolean
}) {
  const title = taskTitle(row)
  const state = taskState(row.status)
  const status = statusLabel(row.status)
  const kind = kindLabel(row.kind)
  const step = taskStep(row)
  const live = row.status === 'running' || row.status === 'queued'
  const elapsed = formatDuration(elapsedMs(row, now))
  const canStop = stopCall(row) !== null
  const usage = row.usage
  return (
    <li
      aria-label={t('webTasks.rowLabel', { title, kind, status })}
      data-task-id={row.taskId}
      data-status={row.status}
      className="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center sm:gap-4 sm:px-5"
    >
      <div className="flex min-w-0 flex-1 items-start gap-3">
        <StatusGlyph state={state} label={status} title={status} className="mt-1.5 shrink-0" />
        <div className="min-w-0 flex-1">
          <div className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
            <span className="truncate font-medium">{title}</span>
            <Badge tone={row.kind === 'acp' || row.kind === 'subagent' ? 'info' : 'neutral'}>
              {kind}
            </Badge>
            <span className="text-small text-text-muted">{status}</span>
          </div>
          {step ? (
            <p className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-1.5 text-small text-text-muted">
              {step.tool ? (
                <span>
                  {t('webTasks.stepUsing')}{' '}
                  <code className="font-mono text-[0.8125rem] text-text">{step.tool}</code>
                </span>
              ) : (
                <span>{step.text}</span>
              )}
              {step.since ? (
                <span className="tabular-nums">
                  {t('webTasks.stepToolFor', { duration: formatDuration(now - step.since) })}
                </span>
              ) : null}
            </p>
          ) : null}
          <p className="mt-0.5 flex min-w-0 flex-wrap items-center gap-x-3 gap-y-0.5 text-small text-text-muted">
            <span>{t('webTasks.agent', { agent: row.agentId })}</span>
            <span className="tabular-nums">
              {row.startedAt
                ? t('webTasks.startedAt', { time: clockTime(row.startedAt) })
                : t('webTasks.queuedAt', { time: clockTime(row.queuedAt) })}
            </span>
            <span className="tabular-nums" title={t('webTasks.usageHint')}>
              {t('webTasks.usage', {
                tokens: formatNum(usage.totalTokens),
                cost: formatCost(usage.costUsd, { decimals: 2 }),
              })}
            </span>
            {row.parentSessionKey ? (
              <Link
                to={sessionKeyToPath(row.parentSessionKey)}
                title={t('webTasks.openParent')}
                className="target inline-flex min-w-0 items-center gap-1 text-accent underline-offset-2 hover:underline"
              >
                <CornerLeftUp className="size-3.5 shrink-0" aria-hidden />
                <span className="truncate">
                  {t('webTasks.from', { parent: sessionShortName(row.parentSessionKey) })}
                </span>
              </Link>
            ) : null}
          </p>
        </div>
      </div>
      <div className="flex shrink-0 items-center gap-2 pl-7 sm:pl-0">
        <span
          className={cn('min-w-[4.5rem] text-right text-small tabular-nums', live && 'text-text')}
          aria-label={live ? `${t('webTasks.elapsed')} ${elapsed}` : undefined}
        >
          {live ? elapsed : t('webTasks.ranFor', { duration: elapsed })}
        </span>
        <Button asChild size="sm" variant="ghost">
          <Link
            to={sessionKeyToPath(row.sessionKey)}
            aria-label={t('webTasks.openTitle', { title })}
          >
            <ArrowUpRight aria-hidden />
            {t('webTasks.open')}
          </Link>
        </Button>
        {canStop ? (
          <Button
            size="sm"
            variant="outline"
            disabled={stopping}
            aria-label={t('webTasks.stopTitle', { title })}
            onClick={() => onStop(row)}
          >
            <CircleStop aria-hidden />
            {stopping ? t('webTasks.stopping') : t('webTasks.stop')}
          </Button>
        ) : null}
      </div>
    </li>
  )
}

function TaskList({
  title,
  rows,
  now,
  onStop,
  stopping,
}: {
  title: string
  rows: readonly TaskRow[]
  now: number
  onStop: (row: TaskRow) => void
  stopping: ReadonlySet<string>
}) {
  const id = useId()
  return (
    <section aria-labelledby={id} className="flex flex-col gap-3">
      <h2 id={id} className="flex items-center gap-2 text-label font-medium text-text-muted">
        {title}
        <span className="tabular-nums">{rows.length}</span>
      </h2>
      <ul
        role="list"
        aria-label={t('webTasks.listLabel', { section: title, count: rows.length })}
        className="divide-y divide-border overflow-hidden rounded-card border border-border bg-surface-1 shadow-card"
      >
        {rows.map((row) => (
          <TaskItem
            key={row.taskId}
            row={row}
            now={now}
            onStop={onStop}
            stopping={stopping.has(row.taskId)}
          />
        ))}
      </ul>
    </section>
  )
}

function TasksSkeleton() {
  return (
    <LoadingRegion label={t('webTasks.loading')} className="flex flex-col gap-3">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {[0, 1, 2, 3].map((i) => (
          <Skeleton key={i} className="h-20" />
        ))}
      </div>
      {[0, 1, 2].map((i) => (
        <Skeleton key={i} className="h-16" />
      ))}
    </LoadingRegion>
  )
}

export function TaskManagerPage() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const connection = useDisplayedConnection()
  const visibleTab = useDocumentVisible()
  const methods = useGatewayMethods()
  const supported = !methods || methods.includes('tasks.active')
  const canSubscribe = !methods || methods.includes('sessions.subscribe')
  const [showSystem, setShowSystem] = useState(readShowSystem)
  const [confirming, setConfirming] = useState<TaskRow | null>(null)
  const [stopping, setStopping] = useState<ReadonlySet<string>>(new Set())

  const query = useQuery({
    queryKey: [...TASKS_QUERY_KEY, showSystem],
    queryFn: async () => {
      await rpc.waitForConnection()
      return readTasks(await rpc.call('tasks.active', tasksParams(showSystem)))
    },
    enabled: supported,
  })

  // Live: read again when work changes (`tasks.changed`), when a session's
  // totals move (`sessions.changed`, asked for while the page is on screen)
  // and on a new connection. A re-read never cancels one in flight.
  useEffect(() => {
    if (!visibleTab || !supported) return
    const refresh = () =>
      void queryClient.invalidateQueries({ queryKey: TASKS_QUERY_KEY }, { cancelRefetch: false })
    const release = canSubscribe ? retainSessionsSubscription(rpc) : null
    const offs = [
      rpc.on('tasks.changed', refresh),
      rpc.on('_hello', refresh),
      onSessionsChanged(rpc, refresh),
    ]
    return () => {
      for (const off of offs) off()
      release?.()
    }
  }, [rpc, queryClient, visibleTab, supported, canSubscribe])

  const rows = query.data
  const { live, recent } = splitTasks(rows ?? [])
  const ticking = visibleTab && live.length > 0
  const now = useNow(1000, ticking)

  const pickSystem = (next: boolean) => {
    setShowSystem(next)
    try {
      localStorage.setItem(SYSTEM_KEY, next ? '1' : '0')
    } catch {
      // Storage unavailable: the choice holds for this page.
    }
  }

  const stop = async (row: TaskRow) => {
    const call = stopCall(row)
    if (!call) return
    setStopping((prev) => new Set(prev).add(row.taskId))
    try {
      await rpc.call(call.method, call.params)
      toast.success(t('webTasks.stopped'))
    } catch (error) {
      toast.error(t('webTasks.stopFailed', { message: errorText(error) }))
    } finally {
      setStopping((prev) => {
        const next = new Set(prev)
        next.delete(row.taskId)
        return next
      })
      void queryClient.invalidateQueries({ queryKey: TASKS_QUERY_KEY })
    }
  }

  const systemId = useId()
  let content
  if (!supported) {
    content = (
      <EmptyState
        icon={<ListChecks />}
        title={t('webTasks.unsupportedTitle')}
        description={t('webTasks.unsupportedBody')}
      />
    )
  } else if (query.isPending) {
    content = <TasksSkeleton />
  } else if (query.isError && !rows) {
    content = (
      <ErrorState
        title={t('webTasks.errorTitle')}
        message={tasksErrorText(query.error)}
        onRetry={() => void query.refetch()}
        retrying={query.isFetching}
      />
    )
  } else {
    const body =
      live.length === 0 && recent.length === 0 ? (
        <EmptyState
          icon={<Bot />}
          title={t('webTasks.emptyTitle')}
          description={t('webTasks.emptyBody')}
        />
      ) : (
        <div className="flex flex-col gap-6">
          <RunningNow rows={live} />
          {live.length > 0 ? (
            <TaskList
              title={t('webTasks.liveSection')}
              rows={live}
              now={now}
              onStop={setConfirming}
              stopping={stopping}
            />
          ) : (
            <EmptyState
              size="sm"
              icon={<Bot />}
              title={t('webTasks.emptyTitle')}
              description={t('webTasks.emptyBody')}
            />
          )}
          {recent.length > 0 ? (
            <TaskList
              title={t('webTasks.recentSection')}
              rows={recent}
              now={now}
              onStop={setConfirming}
              stopping={stopping}
            />
          ) : (
            <p className="text-small text-text-muted">{t('webTasks.recentEmpty')}</p>
          )}
        </div>
      )
    content = query.isError ? (
      <ErrorState
        title={t('webTasks.errorTitle')}
        message={tasksErrorText(query.error)}
        onRetry={() => void query.refetch()}
        retrying={query.isFetching}
      >
        {body}
      </ErrorState>
    ) : (
      body
    )
  }

  return (
    <div className={PAGE_CLASS}>
      <PageHeader
        title={t('webTasks.title')}
        badge={connection !== 'connected' && rows ? <StaleBadge /> : null}
        description={t('webTasks.subtitle')}
        actions={
          <label
            htmlFor={systemId}
            title={t('webTasks.showSystemHint')}
            className="inline-flex cursor-pointer items-center gap-2 text-ui"
          >
            <Switch
              id={systemId}
              checked={showSystem}
              onCheckedChange={pickSystem}
              aria-describedby={`${systemId}-hint`}
            />
            {t('webTasks.showSystem')}
            <span id={`${systemId}-hint`} className="sr-only">
              {t('webTasks.showSystemHint')}
            </span>
          </label>
        }
      />
      {content}
      <AlertDialog
        open={confirming !== null}
        onOpenChange={(open) => (open ? undefined : setConfirming(null))}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t('webTasks.stopConfirmTitle')}</AlertDialogTitle>
            <AlertDialogDescription>
              {confirming ? stopConfirmBody(confirming) : null}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t('webCommon.cancel')}</AlertDialogCancel>
            <AlertDialogAction
              destructive
              onClick={() => {
                const row = confirming
                setConfirming(null)
                if (row) void stop(row)
              }}
            >
              {t('webTasks.stopConfirm')}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  )
}
