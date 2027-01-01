import {
  Bot,
  CheckCircle2,
  Clock,
  Download,
  ExternalLink,
  FileText,
  HelpCircle,
  PanelRightOpen,
  RotateCcw,
  Route,
  Scissors,
  TriangleAlert,
  Undo2,
} from 'lucide-react'
import { lazy, Suspense, useState } from 'react'
import { Link } from 'react-router'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webChat'
import { composeAskAnswer, parseAskQuestions, type AskQuestion } from '@/lib/ask-questions'
import {
  artifactKind,
  artifactKindLabel,
  artifactName,
  artifactSizeLabel,
  isImageArtifact,
  type Artifact,
} from '@/views/chat/transcript/artifacts'
import { harnessDisplayName, isAcpSessionKey } from '@/views/chat/transcript/harness'
import { modelDisplayName } from '@/views/chat/transcript/routerFx'
import { cn } from '@/lib/utils'
import { Button } from '@/web/components/ui/button'
import { useSteady } from '@/web/motion/Steady'
import { sessionKeyToPath } from '@/web/shell/session-url'
import { artifactTarget, useArtifactDownload, useArtifactImage } from '../artifact-files'
import { Markdown } from '../markdown'
import type { Item } from '../model/types'
import { HarnessBadge } from './HarnessBadge'
import { useChatActions } from '../transcript/context'

const DataCard = lazy(async () => ({ default: (await import('./DataCards')).DataCard }))
const TradingCard = lazy(async () => ({ default: (await import('./TradingCards')).TradingCard }))
// With the Session tab's chunk: a transcript without subagents never loads it.
const SubagentAvatar = lazy(async () => ({
  default: (await import('../panels/session/SubagentAvatar')).SubagentAvatar,
}))

// The setup request card travels in its own chunk: only a transcript where an
// agent asked for setup ever loads it.
const SetupToolCard = lazy(async () => ({
  default: (await import('../../setup/SetupToolCard')).SetupToolCard,
}))

const TRADING = new Set(['dca', 'lp', 'markets', 'trigger'])

/** The surface every transcript card shares: a raised card, icon in a tile. */
export const CARD = 'chat-card'
export const CARD_PLACEHOLDER = 'chat-card skeleton-shimmer h-28'

export function CardHeader({
  icon,
  tile,
  title,
  tone,
  children,
}: {
  icon: React.ReactNode
  /** Shown in place of the icon's round tile (a subagent's avatar). */
  tile?: React.ReactNode
  title: React.ReactNode
  /** `accent`: the card asks for a decision (a question). */
  tone?: 'accent'
  children?: React.ReactNode
}) {
  return (
    <header className="chat-card-header">
      {tile ?? (
        <span className="chat-tile" data-tone={tone} aria-hidden>
          {icon}
        </span>
      )}
      <h3 className="min-w-0 flex-1 truncate">{title}</h3>
      {children}
    </header>
  )
}

function CardShell({
  icon,
  tile,
  title,
  tone,
  children,
}: {
  icon: React.ReactNode
  tile?: React.ReactNode
  title: React.ReactNode
  tone?: 'accent'
  children?: React.ReactNode
}) {
  return (
    <section className={cn(CARD, 'text-[length:var(--text-prose)]')}>
      <CardHeader icon={icon} tile={tile} title={title} tone={tone} />
      {children}
    </section>
  )
}

export function AskCard({ payload, answered }: { payload: unknown; answered: boolean }) {
  const { answer } = useChatActions()
  const questions: AskQuestion[] = parseAskQuestions({ name: 'ask_user', result: payload }) ?? []
  const [picks, setPicks] = useState<string[][]>(() => questions.map(() => []))
  const [sent, setSent] = useState(false)
  const locked = answered || sent
  useSteady(questions.length > 0 && !locked)
  if (questions.length === 0) return null

  const toggle = (qi: number, label: string, multi: boolean) =>
    setPicks((prev) =>
      prev.map((list, i) =>
        i !== qi
          ? list
          : multi
            ? list.includes(label)
              ? list.filter((l) => l !== label)
              : [...list, label]
            : [label],
      ),
    )

  const submit = async () => {
    const text = composeAskAnswer(questions, picks)
    if (!text.trim()) return
    setSent(true)
    if (!(await answer(text))) setSent(false)
  }

  return (
    <CardShell icon={<HelpCircle />} title={t('webChat.askTitle')} tone="accent">
      <div className="flex flex-col gap-3">
        {questions.map((q, qi) => (
          <fieldset key={qi} disabled={locked} className="flex flex-col gap-1.5">
            <legend className="mb-1.5 font-medium">{q.question}</legend>
            {q.options.map((opt) => {
              const checked = picks[qi]?.includes(opt.label) ?? false
              return (
                <label key={opt.label} className="chat-option">
                  <input
                    type={q.multiSelect ? 'checkbox' : 'radio'}
                    name={`ask-${qi}`}
                    checked={checked}
                    onChange={() => toggle(qi, opt.label, q.multiSelect)}
                    className="mt-1"
                  />
                  <span>
                    {opt.label}
                    {opt.description ? (
                      <span className="block text-small text-text-muted">{opt.description}</span>
                    ) : null}
                  </span>
                </label>
              )
            })}
          </fieldset>
        ))}
        {locked ? (
          <span className="anim-fade-in inline-flex items-center gap-1.5 text-small text-text-muted">
            <CheckCircle2 className="size-4 text-ok" aria-hidden data-status-icon />
            {t('webChat.askAnswered')}
          </span>
        ) : (
          <div>
            <Button
              size="sm"
              variant="primary"
              onClick={() => void submit()}
              disabled={picks.every((p) => p.length === 0)}
            >
              {t('webChat.askSubmit')}
            </Button>
          </div>
        )}
      </div>
    </CardShell>
  )
}

/** An image artifact's preview on its chip; the file tile until (or unless) it loads. */
function ArtifactThumb({ artifact, sessionKey }: { artifact: Artifact; sessionKey: string }) {
  const image = useArtifactImage(artifact, sessionKey, true)
  if (!image.src) {
    return (
      <span
        className={cn('chat-artifact-thumb chat-tile', !image.failed && 'skeleton-shimmer')}
        aria-hidden
      >
        {image.failed ? <FileText /> : null}
      </span>
    )
  }
  return (
    <img
      src={image.src}
      alt=""
      className="chat-artifact-thumb object-cover"
      data-decorative
      onError={image.onError}
    />
  )
}

export function ArtifactChip({ item }: { item: Extract<Item, { kind: 'artifact' }> }) {
  const { openPanel, sessionKey } = useChatActions()
  const download = useArtifactDownload(sessionKey)
  const artifact = item.artifact
  const name = artifactName(artifact)
  const kind = artifactKind(artifact)
  const hasFile = artifactTarget(artifact) !== null
  return (
    <div className="chat-card chat-artifact lift">
      {isImageArtifact(artifact) && hasFile ? (
        <ArtifactThumb artifact={artifact} sessionKey={sessionKey} />
      ) : (
        <span className="chat-artifact-thumb chat-tile" aria-hidden>
          <FileText />
        </span>
      )}
      <div className="min-w-0 flex-1">
        <p className="truncate font-medium">{name}</p>
        <p className="text-small text-text-muted tabular-nums">
          {artifactKindLabel(kind)} · {artifactSizeLabel(artifact.size)}
        </p>
      </div>
      <Button
        size="icon-sm"
        variant="ghost"
        aria-label={t('webChat.artifactOpen', { name })}
        onClick={(e) => openPanel({ kind: 'artifact', id: item.id, title: name }, e.currentTarget)}
      >
        <PanelRightOpen />
      </Button>
      {hasFile ? (
        <Button
          size="icon-sm"
          variant="ghost"
          aria-label={t('webChat.artifactDownload', { name })}
          onClick={() => void download(artifact)}
        >
          <Download aria-hidden />
        </Button>
      ) : null}
    </div>
  )
}

function firstText(...values: unknown[]): string {
  for (const value of values) {
    if (typeof value === 'string' && value.trim()) return value.trim()
  }
  return ''
}

export function AcpCard({ args, result }: { args: unknown; result: unknown }) {
  const rpc = useRpc()
  const spec = (args ?? {}) as Record<string, unknown>
  let parsed: Record<string, unknown> = {}
  try {
    parsed = (typeof result === 'string' ? JSON.parse(result) : result) as Record<string, unknown>
  } catch {
    parsed = {}
  }
  const key = String(parsed?.session_key ?? parsed?.child_session_key ?? '')
  // The harness: `acp_agent` on the result, `agent` (or `acp_agent`) on the call.
  const agentId = firstText(
    parsed?.acp_agent,
    spec.acp_agent,
    spec.agent,
    spec.agent_id,
    spec.agentId,
    spec.harness,
  )
  const name =
    harnessDisplayName(agentId, parsed?.acp_agent_name ?? parsed?.agent_name) || 'harness'
  const [cancelled, setCancelled] = useState(false)
  return (
    <CardShell
      icon={<Bot />}
      tile={<HarnessBadge agentId={agentId} name={name} />}
      title={t('webChat.acpTitle', { name })}
    >
      {key ? (
        <p className="chat-mono-chip max-w-full">
          <span className="truncate">{key}</span>
        </p>
      ) : null}
      {key ? (
        <div className="chat-card-footer">
          <Button
            size="sm"
            variant="outline"
            disabled={cancelled}
            onClick={() => {
              setCancelled(true)
              void rpc.call('acp.cancel', { session_key: key }).catch(() => setCancelled(false))
            }}
          >
            {cancelled ? t('webChat.acpCancelled') : t('webChat.acpCancel')}
          </Button>
        </div>
      ) : null}
    </CardShell>
  )
}

/** Renders any non-text, non-tool item of a turn. */
/** `write_file (reason); researcher: exec_command` from a completion's `blocked_tools`. */
function refusedToolsLine(raw: unknown): string {
  if (!Array.isArray(raw)) return ''
  return raw
    .filter(
      (entry): entry is Record<string, unknown> => Boolean(entry) && typeof entry === 'object',
    )
    .filter((entry) => typeof entry.tool === 'string' && entry.tool)
    .map((entry) => {
      const who = typeof entry.agent === 'string' && entry.agent ? `${entry.agent}: ` : ''
      const why = typeof entry.reason === 'string' && entry.reason ? ` (${entry.reason})` : ''
      return `${who}${String(entry.tool)}${why}`
    })
    .join('; ')
}

/**
 * A completion's answer: the gateway sends `result` as `{text, truncated, …}`
 * (a plain string in older rows); the terminal reason stands in when it is empty.
 */
function completionSummary(payload: Record<string, unknown>): string {
  const raw = payload.result
  const text =
    typeof raw === 'string'
      ? raw
      : raw && typeof raw === 'object' && typeof (raw as { text?: unknown }).text === 'string'
        ? (raw as { text: string }).text
        : ''
  if (text.trim()) return text
  return typeof payload.terminal_reason === 'string' ? payload.terminal_reason : ''
}

/** Where a harness's work is: its managed worktree, branch and what changed. */
function worktreeLine(raw: unknown): string {
  if (!raw || typeof raw !== 'object') return ''
  const report = raw as Record<string, unknown>
  if (typeof report.path !== 'string' || !report.path) return ''
  return t('webChat.subagentWorktree', {
    path: report.path,
    branch: String(report.branch ?? ''),
    changes:
      (typeof report.diff_stat === 'string' && report.diff_stat.trim()) ||
      t('webChat.subagentWorktreeNoChanges'),
  })
}

/**
 * The coding harness a completion came from, when it was one (`runtime:
 * "acp"`, or an `agent:<agent>:acp:<id>` child): its badge replaces the
 * subagent avatar, as on the desktop's completion card.
 */
function completionHarness(
  payload: Record<string, unknown>,
): { agentId: string; name: string } | null {
  const childKey = firstText(payload.child_session_key, payload.session_key)
  const runtime = firstText(payload.runtime).toLowerCase()
  const acp = runtime === 'acp' || (runtime !== 'subagent' && isAcpSessionKey(childKey))
  if (!acp) return null
  const agentId = firstText(payload.acp_agent)
  return { agentId, name: harnessDisplayName(agentId, payload.acp_agent_name) }
}

export function CardItem({ item, answered }: { item: Item; answered: boolean }) {
  switch (item.kind) {
    case 'ask':
      return <AskCard payload={item.payload} answered={answered} />
    case 'setup':
      return (
        <Suspense fallback={<div className={CARD_PLACEHOLDER} aria-hidden />}>
          <SetupToolCard proposalId={item.proposalId} />
        </Suspense>
      )
    case 'acp':
      return <AcpCard args={item.args} result={item.result} />
    case 'artifact':
      return <ArtifactChip item={item} />
    case 'card':
      return (
        <Suspense fallback={<div className={CARD_PLACEHOLDER} aria-hidden />}>
          {TRADING.has(item.category) ? (
            <TradingCard category={item.category} artifact={item.artifact} />
          ) : (
            <DataCard category={item.category} artifact={item.artifact} />
          )}
        </Suspense>
      )
    case 'compaction':
      return (
        <div
          role="separator"
          aria-label={t('webChat.compacted')}
          className="flex items-center gap-3 py-1 text-label text-text-muted"
        >
          <span className="chat-rule" />
          <Scissors className="size-3.5" aria-hidden />
          {t('webChat.compacted')}
          <span className="chat-rule -scale-x-100" />
        </div>
      )
    case 'routerDecision':
      return (
        <p className="flex items-center gap-1.5 text-small text-text-muted">
          <Route className="size-3.5" aria-hidden />
          {t('webChat.routerDecision', { model: modelDisplayName(item.model) })}
          {item.tier ? (
            <span className="rounded-md border border-border bg-surface-2 px-1.5 font-mono text-small">
              {item.tier}
            </span>
          ) : null}
        </p>
      )
    case 'steering':
      return (
        <p className="chat-notice">
          <Undo2 aria-hidden />
          {t('webChat.steering', { text: item.text })}
        </p>
      )
    case 'restartRecovery':
      return (
        <p data-role="notice" className="chat-notice">
          <RotateCcw aria-hidden />
          {t('webChat.restartRecovery')}
        </p>
      )
    case 'subagentCompletion': {
      const status = String(item.payload.status ?? '')
      const summary = completionSummary(item.payload)
      const child = item.payload.child_session_key
      const refused = refusedToolsLine(item.payload.blocked_tools)
      const worktree = worktreeLine(item.payload.worktree)
      const harness = completionHarness(item.payload)
      return (
        <CardShell
          icon={<Bot />}
          tile={
            harness ? (
              <HarnessBadge agentId={harness.agentId} name={harness.name} />
            ) : typeof child === 'string' && child ? (
              <Suspense
                fallback={
                  <span className="chat-tile" aria-hidden>
                    <Bot />
                  </span>
                }
              >
                <SubagentAvatar seed={child} size={30} className="shrink-0" />
              </Suspense>
            ) : undefined
          }
          title={t('webChat.subagentTitle', { status })}
        >
          {summary ? <Markdown text={summary} /> : null}
          {refused ? (
            <p data-role="notice" className="chat-notice">
              {t('webChat.subagentRefused', { tools: refused })}
            </p>
          ) : null}
          {worktree ? <p className="chat-notice">{worktree}</p> : null}
          {typeof child === 'string' && child ? (
            <div className="chat-card-footer">
              <Button asChild size="sm" variant="outline">
                <Link to={sessionKeyToPath(child)}>
                  <ExternalLink aria-hidden />
                  {t('webChat.subagentOpen')}
                </Link>
              </Button>
            </div>
          ) : null}
        </CardShell>
      )
    }
    case 'cronResult':
      return (
        <CardShell
          icon={<Clock />}
          title={t('webChat.cronResult', { summary: '' }).replace(/:\s*$/, '')}
        >
          <Markdown text={item.text} />
        </CardShell>
      )
    case 'warning':
    case 'error':
      return (
        <p
          role="alert"
          className="chat-notice"
          data-tone={item.kind === 'error' ? 'danger' : 'warn'}
        >
          <TriangleAlert aria-hidden data-status-icon />
          {item.kind === 'error'
            ? t('webChat.errorItem', { text: item.text })
            : t('webChat.warning', { text: item.text })}
        </p>
      )
    case 'note':
      // Local output (`/model`): plain text, shown as written.
      return (
        <pre data-role="note" className="chat-note">
          {item.text}
        </pre>
      )
    default:
      return null
  }
}
