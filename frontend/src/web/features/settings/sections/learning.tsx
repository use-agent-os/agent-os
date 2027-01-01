import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Ban,
  Check,
  Download,
  EyeOff,
  GraduationCap,
  Inbox,
  ListChecks,
  Loader2,
  Lock,
  Pencil,
  PlugZap,
  RefreshCw,
  ShieldOff,
  Trash2,
  X,
} from 'lucide-react'
import { useId, useState } from 'react'
import type * as React from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { getLocale, t, tPlural, type MessageKey } from '@/i18n'
import '@/i18n/en/webSetLearning'
import { gate, requireConnection, type Gate } from '@/lib/disabled-reason'
import { cn } from '@/lib/utils'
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
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/web/components/ui/dialog'
import { SegmentedControl } from '@/web/components/ui/segmented-control'
import { EmptyState, ErrorState, LoadingRegion, Skeleton } from '@/web/components/ui/states'
import { Row, Rows } from '@/web/motion/Rows'
import { Switch } from '@/web/components/ui/switch'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import { CardHeader, Disclosure, Notice, SectionActions } from '../ui'

// Settings › Learning: what the gateway learned from the owner's own
// conversations (`learning.preferences.*`). Off until the owner turns it on;
// a suggestion reaches an agent only once accepted here, after its exact text
// was shown. Every decision names the revision it was made on, so a decision
// about a list that changed elsewhere is refused instead of applied blind.

const LIST = 'learning.preferences.list'
const UPDATE = 'learning.preferences.update'
const LEARNING_KEY = ['learning', 'preferences'] as const
/** Distinct conversations a habit must show up in before it is suggested. */
const THRESHOLD = 3

export type LearningKind = 'preference' | 'behavior' | 'workflow' | 'correction'
export type LearningAction =
  'enable' | 'disable' | 'clear' | 'accept' | 'dismiss' | 'revoke' | 'edit'

export interface LearningItem {
  id: string
  agentId: string
  preference: string
  variant: string
  status: 'pending' | 'accepted'
  reason: string
  instruction: string
  createdAt: string
  decidedAt: string
  variants: string[]
  count: number
  kind: LearningKind
  supersedes?: string
  draft?: string
  steps?: string[]
}

export interface LearningState {
  enabled: boolean
  activatedAt: string
  revision: string
  items: LearningItem[]
  suppressed: Record<string, string[]>
}

interface Decision {
  action: LearningAction
  id?: string
  variant?: string
}

const KINDS: readonly LearningKind[] = ['preference', 'behavior', 'workflow', 'correction']

const str = (value: unknown): string => (typeof value === 'string' ? value : '')
const strings = (value: unknown): string[] =>
  Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : []

/** The wire state, with every field the type promises (a missing one reads as empty). */
export function normalizeState(raw: unknown): LearningState {
  const row = (raw ?? {}) as Record<string, unknown>
  const items = (Array.isArray(row.items) ? row.items : []).flatMap((value): LearningItem[] => {
    if (!value || typeof value !== 'object') return []
    const r = value as Record<string, unknown>
    const id = str(r.id)
    if (!id) return []
    const kind = KINDS.includes(r.kind as LearningKind) ? (r.kind as LearningKind) : 'preference'
    return [
      {
        id,
        agentId: str(r.agentId) || 'main',
        preference: str(r.preference),
        variant: str(r.variant),
        status: r.status === 'accepted' ? 'accepted' : 'pending',
        reason: str(r.reason),
        instruction: str(r.instruction),
        createdAt: str(r.createdAt),
        decidedAt: str(r.decidedAt),
        variants: strings(r.variants),
        count: typeof r.count === 'number' && Number.isFinite(r.count) ? r.count : 0,
        kind,
        ...(str(r.supersedes) ? { supersedes: str(r.supersedes) } : {}),
        ...(typeof r.draft === 'string' ? { draft: r.draft } : {}),
        ...(Array.isArray(r.steps) ? { steps: strings(r.steps) } : {}),
      },
    ]
  })
  const suppressed: Record<string, string[]> = {}
  if (row.suppressed && typeof row.suppressed === 'object') {
    for (const [agent, list] of Object.entries(row.suppressed as Record<string, unknown>)) {
      const codes = strings(list)
      if (codes.length) suppressed[agent] = codes
    }
  }
  return {
    enabled: row.enabled === true,
    activatedAt: str(row.activatedAt),
    revision: str(row.revision),
    items,
    suppressed,
  }
}

function errorCode(error: unknown): string {
  const code = (error as { code?: unknown } | null)?.code
  return typeof code === 'string' ? code : ''
}

function errorMessage(error: unknown): string {
  if (error instanceof Error) return error.message
  if (typeof error === 'object' && error !== null && 'message' in error) {
    return String((error as { message: unknown }).message)
  }
  return String(error)
}

/** The gateway refused a decision made on a revision that is no longer current. */
export function isStaleError(error: unknown): boolean {
  return /stale|revision|conflict/i.test(errorCode(error))
}

/** The connection is not the owner's console. */
export function isOwnerOnlyError(error: unknown): boolean {
  return /operator_required|owner_required|forbidden|unauthorized/i.test(errorCode(error))
}

function formatDate(iso: string): string {
  if (!iso) return t('webSetLearning.dash')
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return t('webSetLearning.dash')
  return new Intl.DateTimeFormat(getLocale(), { dateStyle: 'medium', timeStyle: 'short' }).format(
    date,
  )
}

/** A file name for a draft: its pattern's name in safe characters, `.md`. */
export function draftFileName(item: Pick<LearningItem, 'preference' | 'id'>): string {
  const base = (item.preference || item.id)
    .replace(/[^A-Za-z0-9._-]+/g, '-')
    .replace(/^[-.]+|[-.]+$/g, '')
    .slice(0, 80)
  return `${base || 'skill-draft'}.md`
}

/** Save the draft as a markdown file on this machine. Nothing is sent anywhere. */
function exportDraft(item: LearningItem): void {
  const blob = new Blob([item.draft ?? ''], { type: 'text/markdown;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = draftFileName(item)
  a.rel = 'noopener'
  a.click()
  URL.revokeObjectURL(url)
  toast.success(t('webSetLearning.exported', { name: a.download }))
}

const KIND_LABEL: Record<LearningKind, MessageKey> = {
  preference: 'webSetLearning.kindPreference',
  behavior: 'webSetLearning.kindBehavior',
  workflow: 'webSetLearning.kindWorkflow',
  correction: 'webSetLearning.kindCorrection',
}

const KIND_TONE: Record<LearningKind, 'accent' | 'info' | 'warn' | 'neutral'> = {
  preference: 'accent',
  behavior: 'info',
  workflow: 'neutral',
  correction: 'warn',
}

const DONE: Record<LearningAction, MessageKey> = {
  enable: 'webSetLearning.doneEnable',
  disable: 'webSetLearning.doneDisable',
  clear: 'webSetLearning.doneClear',
  accept: 'webSetLearning.doneAccept',
  dismiss: 'webSetLearning.doneDismiss',
  revoke: 'webSetLearning.doneRevoke',
  edit: 'webSetLearning.doneEdit',
}

function useLearning() {
  const rpc = useRpc()
  return useQuery({
    queryKey: LEARNING_KEY,
    queryFn: async () => {
      await rpc.waitForConnection()
      return normalizeState(await rpc.call(LIST, {}))
    },
  })
}

type Problem =
  | { kind: 'stale' }
  | { kind: 'owner' }
  | { kind: 'failed'; message: string; params: Record<string, unknown> }

/**
 * Sends one decision, on the revision the owner was looking at. A refused
 * stale decision reloads the list and is never retried: what it was about
 * may have changed, so it has to be reviewed again. Any other failure can be
 * retried as it was, on the same revision.
 */
function useDecide() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const [busy, setBusy] = useState<string | null>(null)
  const [problem, setProblem] = useState<Problem | null>(null)

  const send = async (params: Record<string, unknown>): Promise<boolean> => {
    const key = `${String(params.action)}:${String(params.id ?? '')}`
    setBusy(key)
    setProblem(null)
    try {
      const next = normalizeState(await rpc.call(UPDATE, params))
      queryClient.setQueryData(LEARNING_KEY, next)
      toast.success(t(DONE[params.action as LearningAction]))
      return true
    } catch (error) {
      if (isStaleError(error)) {
        setProblem({ kind: 'stale' })
        await queryClient.invalidateQueries({ queryKey: LEARNING_KEY })
      } else if (isOwnerOnlyError(error)) {
        setProblem({ kind: 'owner' })
      } else {
        setProblem({ kind: 'failed', message: errorMessage(error), params })
      }
      return false
    } finally {
      setBusy(null)
    }
  }

  const decide = (decision: Decision): Promise<boolean> => {
    const current = queryClient.getQueryData<LearningState>(LEARNING_KEY)
    if (!current) return Promise.resolve(false)
    return send({
      action: decision.action,
      ...(decision.id !== undefined ? { id: decision.id } : {}),
      ...(decision.variant !== undefined ? { variant: decision.variant } : {}),
      confirmed: true,
      revision: current.revision,
    })
  }

  const retry = () => {
    if (problem?.kind === 'failed') void send(problem.params)
  }

  return {
    decide,
    retry,
    problem,
    dismissProblem: () => setProblem(null),
    busy,
    isBusy: (action: LearningAction, id = '') => busy === `${action}:${id}`,
  }
}

type Decide = ReturnType<typeof useDecide>

interface Confirmation {
  title: string
  body: string
  /** What the decision brings back into use, listed under the body. */
  list?: { label: string; lines: string[]; note: string }
  confirm: string
  danger: boolean
  decision: Decision
}

// ── Status ─────────────────────────────────────────────────────────────────

function StatusCard({
  state,
  write,
  reasonId,
  decider,
  onConfirm,
}: {
  state: LearningState
  write: Gate
  reasonId: string
  decider: Decide
  onConfirm: (c: Confirmation) => void
}) {
  const headingId = useId()
  const labelId = useId()
  const pending = state.items.filter((i) => i.status === 'pending').length
  const accepted = state.items.length - pending
  const agents = new Set(state.items.map((i) => i.agentId)).size
  const toggling = decider.isBusy('enable') || decider.isBusy('disable')
  const hasAnything = state.items.length > 0 || Object.keys(state.suppressed).length > 0
  const describedBy = write.reason ? reasonId : undefined

  const toggle = (on: boolean) => {
    if (on) {
      // While off only accepted items are kept, and turning on applies them
      // again at once: name each one before the owner confirms.
      const kept = state.items.filter((i) => i.status === 'accepted')
      onConfirm({
        title: t('webSetLearning.enableTitle'),
        body: t('webSetLearning.enableBody'),
        list: kept.length
          ? {
              label: tPlural('webSetLearning.enableKept', kept.length),
              lines: kept.map((i) => `${i.agentId}: ${i.instruction || i.preference || i.id}`),
              note: t('webSetLearning.enableKeptBody'),
            }
          : undefined,
        confirm: t('webSetLearning.enableConfirm'),
        danger: false,
        decision: { action: 'enable' },
      })
    } else {
      // Turning off drops evidence and every waiting suggestion for good.
      onConfirm({
        title: t('webSetLearning.disableTitle'),
        body: t('webSetLearning.disableBody'),
        confirm: t('webSetLearning.disableConfirm'),
        danger: true,
        decision: { action: 'disable' },
      })
    }
  }

  return (
    <section aria-labelledby={headingId} className="set-card flex flex-col gap-4">
      <CardHeader
        headingId={headingId}
        title={t('webSetLearning.statusTitle')}
        description={t('webSetLearning.statusHelp')}
        icon={<GraduationCap />}
        actions={
          <Badge tone={state.enabled ? 'ok' : 'neutral'} dot>
            {state.enabled ? t('webSetLearning.stateOn') : t('webSetLearning.stateOff')}
          </Badge>
        }
        className="mb-0"
      />
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Switch
          checked={state.enabled}
          disabled={write.disabled || toggling}
          aria-labelledby={labelId}
          aria-describedby={describedBy}
          onCheckedChange={toggle}
        />
        <span id={labelId} className="font-medium">
          {t('webSetLearning.toggleLabel')}
        </span>
        {toggling ? <Loader2 className="size-4 animate-spin text-text-muted" aria-hidden /> : null}
        {state.enabled && state.activatedAt ? (
          <span className="text-small text-text-muted sm:ml-auto">
            {t('webSetLearning.activeSince', { date: formatDate(state.activatedAt) })}
          </span>
        ) : null}
      </div>
      {!state.enabled ? (
        <Notice tone="info" icon={<Lock data-status-icon />}>
          <p className="font-medium">{t('webSetLearning.offTitle')}</p>
          <p className="text-small text-text-muted">{t('webSetLearning.offBody')}</p>
        </Notice>
      ) : null}
      <dl className="grid grid-cols-3 gap-2">
        {(
          [
            ['webSetLearning.tilePending', pending],
            ['webSetLearning.tileAccepted', accepted],
            ['webSetLearning.tileAgents', agents],
          ] as const
        ).map(([label, value]) => (
          <div
            key={label}
            className="flex min-w-0 flex-col rounded-control border border-border bg-surface-1 px-3 py-2"
          >
            <dt className="truncate text-small text-text-muted">{t(label)}</dt>
            <dd className="text-lg font-semibold tabular-nums">{value}</dd>
          </div>
        ))}
      </dl>
      <Disclosure summary={t('webSetLearning.rules')} open={!state.enabled}>
        <ul className="ml-5 list-disc space-y-1 text-small text-text-muted">
          <li>{t('webSetLearning.rule1', { threshold: THRESHOLD })}</li>
          <li>{t('webSetLearning.rule2')}</li>
          <li>{t('webSetLearning.rule3')}</li>
          <li>{t('webSetLearning.rule4')}</li>
        </ul>
      </Disclosure>
      {hasAnything || state.enabled ? (
        <div className="flex justify-end border-t border-border pt-3">
          <Button
            size="sm"
            variant="danger-soft"
            disabled={write.disabled || decider.isBusy('clear')}
            aria-describedby={describedBy}
            onClick={() =>
              onConfirm({
                title: t('webSetLearning.clearTitle'),
                body: t('webSetLearning.clearBody'),
                confirm: t('webSetLearning.clear'),
                danger: true,
                decision: { action: 'clear' },
              })
            }
          >
            <Trash2 aria-hidden />
            {t('webSetLearning.clear')}
          </Button>
        </div>
      ) : null}
    </section>
  )
}

// ── One item ───────────────────────────────────────────────────────────────

function Meta({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col">
      <dt className="text-small text-text-muted">{label}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </div>
  )
}

function Steps({ steps, className }: { steps: string[]; className?: string }) {
  return (
    <ol
      aria-label={t('webSetLearning.steps')}
      className={cn('ml-6 list-decimal space-y-0.5 marker:text-text-muted', className)}
    >
      {steps.map((step, i) => (
        <li key={`${i}:${step}`}>
          <code className="font-mono text-small">{step}</code>
        </li>
      ))}
    </ol>
  )
}

/**
 * A workflow, or a correction to one: it carries a skill draft or more than
 * one step. Read from the data, since a correction arrives as `correction`.
 */
function hasWorkflow(item: LearningItem): boolean {
  return !!item.draft || (item.steps?.length ?? 0) > 1
}

function ItemCard({
  item,
  replaced,
  correction,
  write,
  reasonId,
  decider,
  onReview,
  onEdit,
  onConfirm,
}: {
  item: LearningItem
  /** The accepted item a correction replaces, when it is still there. */
  replaced: LearningItem | null
  /** The correction waiting to replace this accepted item; revoking removes it. */
  correction: LearningItem | null
  write: Gate
  reasonId: string
  decider: Decide
  onReview: (item: LearningItem) => void
  onEdit: (item: LearningItem) => void
  onConfirm: (c: Confirmation) => void
}) {
  const titleId = useId()
  const pending = item.status === 'pending'
  const describedBy = write.reason ? reasonId : undefined
  const busy = decider.busy !== null && decider.busy.endsWith(`:${item.id}`)
  const isWorkflow = hasWorkflow(item)
  const steps = item.steps ?? []
  const title = item.instruction || item.preference || item.id

  return (
    <article
      aria-labelledby={titleId}
      aria-busy={busy || undefined}
      className="set-card flex h-full flex-col gap-3"
    >
      <header className="flex flex-col gap-1.5">
        <div className="flex flex-wrap items-center gap-1.5">
          <Badge tone={KIND_TONE[item.kind]}>{t(KIND_LABEL[item.kind])}</Badge>
          <Badge tone={pending ? 'warn' : 'ok'} variant="outline">
            {pending ? t('webSetLearning.statusPending') : t('webSetLearning.statusAccepted')}
          </Badge>
          {busy ? <Loader2 className="size-4 animate-spin text-text-muted" aria-hidden /> : null}
        </div>
        <h3 id={titleId} className="text-pretty font-medium">
          {title}
        </h3>
        {item.preference ? (
          <p className="font-mono text-small break-all text-text-muted">
            {item.preference}
            {item.variant ? ` · ${item.variant}` : ''}
          </p>
        ) : null}
        {item.supersedes ? (
          <p className="text-small text-pretty text-warn">
            {replaced
              ? t('webSetLearning.replaces', { text: replaced.instruction || replaced.id })
              : t('webSetLearning.replacesUnknown')}
          </p>
        ) : null}
      </header>

      <dl className="grid grid-cols-1 gap-x-4 gap-y-2 text-small sm:grid-cols-3">
        <Meta label={t('webSetLearning.agent')}>{item.agentId}</Meta>
        <Meta label={t('webSetLearning.evidenceLabel')}>
          {tPlural('webSetLearning.evidence', item.count)}
        </Meta>
        <Meta
          label={pending ? t('webSetLearning.suggestedLabel') : t('webSetLearning.decidedLabel')}
        >
          {formatDate(pending ? item.createdAt : item.decidedAt || item.createdAt)}
        </Meta>
      </dl>

      {item.reason ? (
        <p className="rounded-control border-l-2 border-accent/40 bg-surface-1 px-3 py-2 text-small text-pretty">
          {item.reason}
        </p>
      ) : null}

      {isWorkflow ? (
        <div className="flex flex-col gap-2">
          {steps.length ? <Steps steps={steps} /> : null}
          <p className="text-small text-text-muted">{t('webSetLearning.draftNote')}</p>
          {item.draft ? (
            <Disclosure summary={t('webSetLearning.draft')} className="text-small">
              <pre
                tabIndex={0}
                className="max-h-80 overflow-auto rounded-control border border-border bg-surface-inset p-3 font-mono text-small whitespace-pre-wrap shadow-inset"
              >
                {item.draft}
              </pre>
            </Disclosure>
          ) : null}
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-2 border-t border-border pt-3">
        {pending ? (
          <>
            <Button
              size="sm"
              disabled={write.disabled || busy}
              aria-describedby={describedBy}
              onClick={() => onReview(item)}
            >
              <Check aria-hidden />
              {t('webSetLearning.review')}
            </Button>
            {item.variants.length > 1 ? (
              <Button
                size="sm"
                variant="outline"
                disabled={write.disabled || busy}
                aria-describedby={describedBy}
                onClick={() => onEdit(item)}
              >
                <Pencil aria-hidden />
                {t('webSetLearning.edit')}
              </Button>
            ) : null}
          </>
        ) : null}
        {isWorkflow && item.draft ? (
          <Button size="sm" variant="outline" onClick={() => exportDraft(item)}>
            <Download aria-hidden />
            {t('webSetLearning.exportMarkdown')}
          </Button>
        ) : null}
        <span className="flex-1" />
        {pending ? (
          <Button
            size="sm"
            variant="ghost"
            disabled={write.disabled || busy}
            aria-describedby={describedBy}
            onClick={() =>
              onConfirm({
                title: t('webSetLearning.dismissTitle'),
                body: t('webSetLearning.dismissBody'),
                confirm: t('webSetLearning.dismiss'),
                danger: false,
                decision: { action: 'dismiss', id: item.id },
              })
            }
          >
            <X aria-hidden />
            {t('webSetLearning.dismiss')}
          </Button>
        ) : (
          <Button
            size="sm"
            variant="danger-soft"
            disabled={write.disabled || busy}
            aria-describedby={describedBy}
            onClick={() =>
              onConfirm({
                title: t('webSetLearning.revokeTitle'),
                body: correction
                  ? t('webSetLearning.revokeCorrectionBody')
                  : t('webSetLearning.revokeBody'),
                confirm: t('webSetLearning.revoke'),
                danger: true,
                decision: { action: 'revoke', id: item.id },
              })
            }
          >
            <Ban aria-hidden />
            {t('webSetLearning.revoke')}
          </Button>
        )}
      </div>
    </article>
  )
}

function ItemList({
  title,
  help,
  empty,
  icon,
  items,
  all,
  ...rest
}: {
  title: string
  help: string
  empty: string
  icon: React.ReactNode
  items: LearningItem[]
  all: LearningItem[]
  write: Gate
  reasonId: string
  decider: Decide
  onReview: (item: LearningItem) => void
  onEdit: (item: LearningItem) => void
  onConfirm: (c: Confirmation) => void
}) {
  const headingId = useId()
  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-3">
      <CardHeader
        headingId={headingId}
        title={title}
        description={help}
        icon={icon}
        actions={<Badge>{items.length}</Badge>}
        className="mb-0"
      />
      {items.length === 0 ? (
        <p className="rounded-card border border-dashed border-border px-4 py-5 text-center text-small text-text-muted">
          {empty}
        </p>
      ) : (
        <div className="-mb-3 grid grid-cols-1 gap-x-3 xl:grid-cols-2">
          <Rows>
            {items.map((item) => (
              <Row as="div" key={item.id}>
                <div className="h-full pb-3">
                  <ItemCard
                    item={item}
                    replaced={
                      item.supersedes
                        ? (all.find((other) => other.id === item.supersedes) ?? null)
                        : null
                    }
                    correction={
                      item.status === 'accepted'
                        ? (all.find((o) => o.status === 'pending' && o.supersedes === item.id) ??
                          null)
                        : null
                    }
                    {...rest}
                  />
                </div>
              </Row>
            ))}
          </Rows>
        </div>
      )}
    </section>
  )
}

// ── Dialogs ────────────────────────────────────────────────────────────────

function Quote({ children }: { children: React.ReactNode }) {
  return (
    <blockquote className="rounded-control border border-border bg-surface-inset px-3 py-2 text-pretty whitespace-pre-wrap shadow-inset">
      {children}
    </blockquote>
  )
}

function ReviewDialog({
  item,
  replaced,
  decider,
  onClose,
}: {
  item: LearningItem | null
  replaced: LearningItem | null
  decider: Decide
  onClose: () => void
}) {
  const beforeId = useId()
  const afterId = useId()
  const replacing = !!item?.supersedes
  const busy = !!item && decider.isBusy('accept', item.id)

  const accept = async () => {
    if (!item) return
    await decider.decide({ action: 'accept', id: item.id })
    onClose()
  }

  return (
    <Dialog open={item !== null} onOpenChange={(open) => (open ? undefined : onClose())}>
      <DialogContent className="sm:max-w-xl">
        {item ? (
          <>
            <DialogHeader>
              <DialogTitle>
                {replacing
                  ? t('webSetLearning.reviewReplaceTitle')
                  : t('webSetLearning.reviewTitle')}
              </DialogTitle>
              <DialogDescription>
                {replacing
                  ? t('webSetLearning.reviewReplaceBody', { agent: item.agentId })
                  : t('webSetLearning.reviewBody', { agent: item.agentId })}
              </DialogDescription>
            </DialogHeader>
            {replacing ? (
              <div className="grid gap-3 sm:grid-cols-2">
                <div role="group" aria-labelledby={beforeId} className="flex flex-col gap-1.5">
                  <p id={beforeId} className="text-small font-medium text-text-muted">
                    {t('webSetLearning.reviewBefore')}
                  </p>
                  <Quote>
                    {replaced ? replaced.instruction : t('webSetLearning.replacesUnknown')}
                  </Quote>
                </div>
                <div role="group" aria-labelledby={afterId} className="flex flex-col gap-1.5">
                  <p id={afterId} className="text-small font-medium text-accent">
                    {t('webSetLearning.reviewAfter')}
                  </p>
                  <Quote>{item.instruction}</Quote>
                </div>
              </div>
            ) : (
              <Quote>{item.instruction}</Quote>
            )}
            {hasWorkflow(item) ? (
              <div className="flex flex-col gap-2 text-small">
                {item.steps?.length ? <Steps steps={item.steps} /> : null}
                <p className="text-text-muted">{t('webSetLearning.reviewWorkflow')}</p>
              </div>
            ) : null}
            <p className="text-small text-text-muted">
              {tPlural('webSetLearning.evidence', item.count)}
              {item.reason ? ` — ${item.reason}` : ''}
            </p>
            <DialogFooter>
              <Button variant="outline" onClick={onClose}>
                {t('webSetLearning.cancel')}
              </Button>
              <Button disabled={busy} onClick={() => void accept()}>
                {busy ? <Loader2 className="animate-spin" aria-hidden /> : <Check aria-hidden />}
                {replacing ? t('webSetLearning.replace') : t('webSetLearning.accept')}
              </Button>
            </DialogFooter>
          </>
        ) : null}
      </DialogContent>
    </Dialog>
  )
}

function EditDialog({
  item,
  decider,
  onClose,
}: {
  item: LearningItem | null
  decider: Decide
  onClose: () => void
}) {
  // Keyed by the item, so each opening starts from the item's own variant.
  return (
    <Dialog open={item !== null} onOpenChange={(open) => (open ? undefined : onClose())}>
      <DialogContent>
        {item ? (
          <EditForm
            key={`${item.id}:${item.variant}`}
            item={item}
            decider={decider}
            onClose={onClose}
          />
        ) : null}
      </DialogContent>
    </Dialog>
  )
}

function EditForm({
  item,
  decider,
  onClose,
}: {
  item: LearningItem
  decider: Decide
  onClose: () => void
}) {
  const [variant, setVariant] = useState(item.variant)
  const name = useId()
  const legendId = useId()
  const busy = decider.isBusy('edit', item.id)
  const changed = variant !== item.variant

  const save = async () => {
    if (!changed) return
    await decider.decide({ action: 'edit', id: item.id, variant })
    onClose()
  }

  return (
    <form
      className="flex flex-col gap-4"
      onSubmit={(e) => {
        e.preventDefault()
        void save()
      }}
    >
      <DialogHeader>
        <DialogTitle>{t('webSetLearning.editTitle')}</DialogTitle>
        <DialogDescription>{t('webSetLearning.editBody')}</DialogDescription>
      </DialogHeader>
      <Quote>{item.instruction}</Quote>
      <div role="radiogroup" aria-labelledby={legendId} className="flex flex-col gap-2">
        <p id={legendId} className="text-small font-medium text-text-muted">
          {t('webSetLearning.editVariants')}
        </p>
        {item.variants.map((option) => (
          <label
            key={option}
            className={cn(
              'press flex cursor-pointer items-center gap-3 rounded-control border px-3 py-2 has-focus-visible:ring-2 has-focus-visible:ring-ring',
              option === variant
                ? 'border-accent/60 bg-accent-tint'
                : 'border-border bg-surface-1 hover:bg-surface-2',
            )}
          >
            <input
              type="radio"
              name={name}
              value={option}
              checked={option === variant}
              onChange={() => setVariant(option)}
              className="size-4 shrink-0 accent-[var(--accent)]"
            />
            <span className="min-w-0 font-mono text-small break-all">{option}</span>
          </label>
        ))}
      </div>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose}>
          {t('webSetLearning.cancel')}
        </Button>
        <Button type="submit" disabled={!changed || busy}>
          {busy ? <Loader2 className="animate-spin" aria-hidden /> : null}
          {busy ? t('webSetLearning.saving') : t('webSetLearning.save')}
        </Button>
      </DialogFooter>
    </form>
  )
}

function ConfirmDialog({
  confirmation,
  decider,
  onClose,
}: {
  confirmation: Confirmation | null
  decider: Decide
  onClose: () => void
}) {
  const listId = useId()
  const list = confirmation?.list
  return (
    <AlertDialog
      open={confirmation !== null}
      onOpenChange={(open) => (open ? undefined : onClose())}
    >
      <AlertDialogContent>
        {confirmation ? (
          <>
            <AlertDialogHeader>
              <AlertDialogTitle>{confirmation.title}</AlertDialogTitle>
              <AlertDialogDescription>{confirmation.body}</AlertDialogDescription>
            </AlertDialogHeader>
            {list ? (
              <div className="flex flex-col gap-2 text-small">
                <p id={listId} className="font-medium">
                  {list.label}
                </p>
                <ul
                  aria-labelledby={listId}
                  className="flex list-disc flex-col gap-1 pl-5 text-pretty"
                >
                  {list.lines.map((line, n) => (
                    <li key={n}>{line}</li>
                  ))}
                </ul>
                <p className="text-pretty text-text-muted">{list.note}</p>
              </div>
            ) : null}
            <AlertDialogFooter>
              <AlertDialogCancel>{t('webSetLearning.cancel')}</AlertDialogCancel>
              <AlertDialogAction
                destructive={confirmation.danger}
                onClick={() => {
                  void decider.decide(confirmation.decision)
                  onClose()
                }}
              >
                {confirmation.confirm}
              </AlertDialogAction>
            </AlertDialogFooter>
          </>
        ) : null}
      </AlertDialogContent>
    </AlertDialog>
  )
}

// ── Section ────────────────────────────────────────────────────────────────

function Suppressed({ suppressed }: { suppressed: Record<string, string[]> }) {
  const agents = Object.keys(suppressed).sort()
  const count = agents.reduce((n, agent) => n + suppressed[agent]!.length, 0)
  if (!count) return null
  return (
    <Disclosure
      variant="card"
      summary={
        <span className="inline-flex items-center gap-2">
          <EyeOff className="size-4 text-text-muted" aria-hidden />
          {tPlural('webSetLearning.suppressedTitle', count)}
        </span>
      }
    >
      <p className="mb-2 text-small text-text-muted">{t('webSetLearning.suppressedHelp')}</p>
      <dl className="flex flex-col gap-2">
        {agents.map((agent) => (
          <div key={agent} className="flex flex-col gap-1">
            <dt className="text-small font-medium">{agent}</dt>
            <dd>
              <ul className="flex flex-wrap gap-1.5">
                {suppressed[agent]!.map((code) => (
                  <li key={code}>
                    <code className="rounded-control border border-border bg-surface-1 px-1.5 py-0.5 font-mono text-small break-all">
                      {code}
                    </code>
                  </li>
                ))}
              </ul>
            </dd>
          </div>
        ))}
      </dl>
    </Disclosure>
  )
}

function ProblemNotice({ decider }: { decider: Decide }) {
  const problem = decider.problem
  if (!problem) return null
  if (problem.kind === 'stale') {
    return (
      <Notice
        role="alert"
        tone="warn"
        actions={
          <Button size="sm" variant="ghost" onClick={decider.dismissProblem}>
            {t('webSetLearning.cancel')}
          </Button>
        }
      >
        {t('webSetLearning.stale')}
      </Notice>
    )
  }
  if (problem.kind === 'owner') {
    return (
      <Notice role="alert" tone="danger" icon={<ShieldOff data-status-icon />}>
        {t('webSetLearning.ownerOnlyAction')}
      </Notice>
    )
  }
  return (
    <Notice
      role="alert"
      tone="danger"
      actions={
        <Button
          size="sm"
          variant="outline"
          disabled={decider.busy !== null}
          onClick={decider.retry}
        >
          <RefreshCw aria-hidden />
          {t('webSetLearning.retry')}
        </Button>
      }
    >
      {t('webSetLearning.failed', { message: problem.message })}
    </Notice>
  )
}

function LoadingView() {
  return (
    <LoadingRegion label={t('webSetLearning.loading')} className="flex flex-col gap-4">
      <Skeleton className="h-48 w-full rounded-card" />
      <Skeleton className="h-32 w-full rounded-card" />
      <Skeleton className="h-32 w-full rounded-card" />
    </LoadingRegion>
  )
}

export function LearningSection() {
  const query = useLearning()
  const decider = useDecide()
  const write = gate(requireConnection(useDisplayedConnection()))
  const reasonId = useId()
  const [agent, setAgent] = useState('all')
  const [reviewing, setReviewing] = useState<string | null>(null)
  const [editing, setEditing] = useState<string | null>(null)
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null)

  const refresh = (
    <SectionActions>
      <Button
        size="sm"
        variant="outline"
        disabled={query.isFetching}
        onClick={() => void query.refetch()}
      >
        <RefreshCw className={query.isFetching ? 'animate-spin' : undefined} aria-hidden />
        {t('webSetLearning.refresh')}
      </Button>
    </SectionActions>
  )

  if (query.isPending) {
    return (
      <>
        {refresh}
        <LoadingView />
      </>
    )
  }

  if (query.isError && !query.data) {
    const code = errorCode(query.error)
    return (
      <>
        {refresh}
        {code === 'METHOD_NOT_FOUND' ? (
          <EmptyState
            icon={<PlugZap />}
            title={t('webSetLearning.unsupportedTitle')}
            description={t('webSetLearning.unsupportedBody')}
          />
        ) : isOwnerOnlyError(query.error) ? (
          <EmptyState
            icon={<ShieldOff />}
            title={t('webSetLearning.ownerOnlyTitle')}
            description={t('webSetLearning.ownerOnlyBody')}
          />
        ) : (
          <ErrorState
            title={t('webSetLearning.loadFailed')}
            message={errorMessage(query.error)}
            retrying={query.isFetching}
            onRetry={() => void query.refetch()}
          />
        )}
      </>
    )
  }

  const state = query.data!
  const agents = [...new Set(state.items.map((i) => i.agentId))].sort()
  const shownAgent = agent !== 'all' && agents.includes(agent) ? agent : 'all'
  const visible = state.items.filter((i) => shownAgent === 'all' || i.agentId === shownAgent)
  const pending = visible.filter((i) => i.status === 'pending')
  const accepted = visible.filter((i) => i.status === 'accepted')
  const byId = (id: string | null) =>
    id === null ? null : (state.items.find((i) => i.id === id) ?? null)
  const reviewItem = byId(reviewing)
  const editItem = byId(editing)
  const listProps = {
    all: state.items,
    write,
    reasonId,
    decider,
    onReview: (item: LearningItem) => setReviewing(item.id),
    onEdit: (item: LearningItem) => setEditing(item.id),
    onConfirm: setConfirmation,
  }

  return (
    <div className="flex flex-col gap-6">
      {refresh}
      {query.isError ? (
        <ErrorState
          title={t('webSetLearning.loadFailed')}
          message={errorMessage(query.error)}
          retrying={query.isFetching}
          onRetry={() => void query.refetch()}
        />
      ) : null}
      {write.reason ? (
        <p id={reasonId} className="text-small text-text-muted">
          {write.reason}
        </p>
      ) : null}
      <ProblemNotice decider={decider} />
      <StatusCard
        state={state}
        write={write}
        reasonId={reasonId}
        decider={decider}
        onConfirm={setConfirmation}
      />

      {state.items.length === 0 ? (
        state.enabled ? (
          <EmptyState
            icon={<Inbox />}
            size="sm"
            title={t('webSetLearning.emptyTitle')}
            description={t('webSetLearning.emptyBody', { threshold: THRESHOLD })}
          />
        ) : null
      ) : (
        <>
          {agents.length > 1 ? (
            <SegmentedControl
              aria-label={t('webSetLearning.agentFilter')}
              size="sm"
              className="self-start"
              value={shownAgent}
              onChange={setAgent}
              options={[
                { value: 'all', label: t('webSetLearning.allAgents') },
                ...agents.map((id) => ({ value: id, label: id })),
              ]}
            />
          ) : null}
          <ItemList
            title={t('webSetLearning.pendingTitle')}
            help={t('webSetLearning.pendingHelp')}
            empty={
              shownAgent === 'all'
                ? t('webSetLearning.emptyPending')
                : t('webSetLearning.emptyFiltered')
            }
            icon={<Inbox />}
            items={pending}
            {...listProps}
          />
          <ItemList
            title={t('webSetLearning.acceptedTitle')}
            help={t('webSetLearning.acceptedHelp')}
            empty={
              shownAgent === 'all'
                ? t('webSetLearning.emptyAccepted')
                : t('webSetLearning.emptyFiltered')
            }
            icon={<ListChecks />}
            items={accepted}
            {...listProps}
          />
        </>
      )}

      <Suppressed suppressed={state.suppressed} />

      <ReviewDialog
        item={reviewItem}
        replaced={reviewItem?.supersedes ? byId(reviewItem.supersedes) : null}
        decider={decider}
        onClose={() => setReviewing(null)}
      />
      <EditDialog item={editItem} decider={decider} onClose={() => setEditing(null)} />
      <ConfirmDialog
        confirmation={confirmation}
        decider={decider}
        onClose={() => setConfirmation(null)}
      />
    </div>
  )
}
