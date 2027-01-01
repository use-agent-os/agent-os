import { CheckCheck, Inbox, RefreshCw, ShieldCheck, SlidersHorizontal, Zap } from 'lucide-react'
import { lazy, Suspense, useEffect, useState } from 'react'
import { t, tPlural } from '@/i18n'
import '@/i18n/en/webSetAccess'
import '@/i18n/en/webSetup'
import { gate, requireConnection, type Gate } from '@/lib/disabled-reason'
import { cn } from '@/lib/utils'
import {
  approvalMonitor,
  configuredPermissionMode,
  normalizePermissionMode,
  useApprovals,
} from '@/services/approval-monitor'
import {
  approvalCardDetail,
  permissionBypassWarning,
  permissionModeOptions,
  permissionModeTone,
} from '@/views/approvals/logic'
import { configValueAt } from '@/views/config/logic'
import { StatusDot } from '@/web/components/ui/badge'
import { Button } from '@/web/components/ui/button'
import { SectionHeader } from '@/web/components/ui/section-header'
import { EmptyState } from '@/web/components/ui/states'
import { usePresence } from '@/web/features/home/overview-ui'
import { ApprovalCard } from '@/web/shell/ApprovalTray'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import { Steady } from '@/web/motion/Steady'
import { useConfigEditor } from '../config-editor'
import type { ConfigEditor } from '../config-editor'
import { ConfigField, useRegisterFields } from '../fields'
import { SaveBar } from '../SaveBar'
import { CardHeader, Disclosure, Notice } from '../ui'

const RememberedBrowsers = lazy(async () => ({
  default: (await import('@/web/features/setup/RememberedBrowsers')).RememberedBrowsers,
}))

// Settings › Approvals: the one permission mode (`permissions.mode` in the
// gateway config, explicit save) and the pending requests with their full
// arguments. A single chat or automation can still pick its own mode where it
// is started; that choice is not a setting.

function useWriteGate(): Gate {
  return gate(requireConnection(useDisplayedConnection()))
}

function GateReason({ gate: g, className }: { gate: Gate; className?: string }) {
  return g.reason ? <p className={cn('text-small text-text-muted', className)}>{g.reason}</p> : null
}

const TONE_BORDER = {
  ok: 'border-accent/60 bg-accent-tint',
  warn: 'border-warn/60 bg-warn/10',
  danger: 'border-danger/60 bg-danger/10',
} as const

interface Choice {
  value: string
  label: string
  desc: string
}

/** A radio group of cards; `tone` colours the selected card. */
function ChoiceGroup({
  name,
  label,
  choices,
  value,
  disabled,
  tone = () => 'ok',
  onChange,
}: {
  name: string
  label: string
  choices: readonly Choice[]
  value: string
  disabled?: boolean
  tone?: (value: string) => keyof typeof TONE_BORDER
  onChange: (value: string) => void
}) {
  return (
    <div role="radiogroup" aria-label={label} className="grid gap-2.5">
      {choices.map((choice) => {
        const checked = choice.value === value
        return (
          <label
            key={choice.value}
            className={cn(
              'press flex cursor-pointer items-start gap-3 border p-4 has-focus-visible:ring-2 has-focus-visible:ring-ring has-disabled:cursor-not-allowed has-disabled:opacity-60',
              checked
                ? cn('rounded-well', TONE_BORDER[tone(choice.value)])
                : 'well border-transparent hover:bg-soft',
            )}
          >
            <input
              type="radio"
              name={name}
              value={choice.value}
              checked={checked}
              disabled={disabled}
              onChange={() => onChange(choice.value)}
              className="mt-1 size-4 shrink-0 accent-[var(--accent)]"
            />
            <span className="min-w-0">
              <span className="block font-medium">{choice.label}</span>
              <span className="mt-0.5 block text-small text-pretty text-text-muted">
                {choice.desc}
              </span>
            </span>
          </label>
        )
      })}
    </div>
  )
}

const MODE_PATH = 'permissions.mode'

/**
 * The permission mode: three cards bound to `permissions.mode`. A config that
 * never set it shows what the gateway uses for it (Auto, or what an older
 * `default_mode` stands for) and writes nothing until a card is picked.
 */
function PermissionModeSetting({
  editor,
  write,
  disabled,
}: {
  editor: ConfigEditor
  write: Gate
  disabled: boolean
}) {
  const edited = normalizePermissionMode(editor.value(MODE_PATH))
  const mode =
    edited ||
    configuredPermissionMode({
      default_mode: configValueAt(editor.config, 'permissions.default_mode'),
    })
  const error = editor.state.kind === 'invalid' ? editor.state.fields[MODE_PATH] : undefined
  return (
    <section
      aria-labelledby="approvals-mode"
      data-field-id={MODE_PATH}
      className="set-card flex flex-col gap-3"
    >
      <CardHeader
        headingId="approvals-mode"
        title={t('webSetAccess.apModeTitle')}
        description={t('webSetAccess.apModeHelp')}
        icon={<SlidersHorizontal />}
        className="mb-0"
      />
      <ChoiceGroup
        name="permission-mode"
        label={t('webSetAccess.apModeTitle')}
        choices={permissionModeOptions()}
        value={mode}
        disabled={disabled}
        tone={permissionModeTone}
        onChange={(next) => editor.set(MODE_PATH, next)}
      />
      {mode === 'bypass' ? (
        <Notice role="alert" tone="danger" className="text-small">
          {permissionBypassWarning()}
        </Notice>
      ) : null}
      <p className="text-small text-text-muted">{t('webSetAccess.apModeScope')}</p>
      <GateReason gate={write} />
      {error ? (
        <Notice role="alert" tone="danger" className="text-small">
          {error}
        </Notice>
      ) : null}
    </section>
  )
}

const AUTO_APPLY_PATH = 'setup.auto_apply'
const AUTO_APPLY_DEFAULT = 'operator'

function autoApplyChoices(): Choice[] {
  return [
    {
      value: 'operator',
      label: t('webSetup.autoApplyOperator'),
      desc: t('webSetup.autoApplyOperatorDesc'),
    },
    { value: 'all', label: t('webSetup.autoApplyAll'), desc: t('webSetup.autoApplyAllDesc') },
    {
      value: 'never',
      label: t('webSetup.autoApplyNever'),
      desc: t('webSetup.autoApplyNeverDesc'),
    },
  ]
}

/** `setup.auto_apply` as three cards, like the permission mode above it. */
function AutoApplySetting({ editor, disabled }: { editor: ConfigEditor; disabled: boolean }) {
  const raw = editor.value(AUTO_APPLY_PATH)
  const value = typeof raw === 'string' && raw ? raw : AUTO_APPLY_DEFAULT
  const error = editor.state.kind === 'invalid' ? editor.state.fields[AUTO_APPLY_PATH] : undefined
  return (
    <div data-field-id={AUTO_APPLY_PATH} className="flex flex-col gap-2 pt-2 pb-2">
      <ChoiceGroup
        name="setup-auto-apply"
        label={t('webSetup.autoApplyLabel')}
        choices={autoApplyChoices()}
        value={value}
        disabled={disabled}
        tone={(v) => (v === 'all' ? 'warn' : 'ok')}
        onChange={(next) => editor.set(AUTO_APPLY_PATH, next)}
      />
      {error ? (
        <Notice role="alert" tone="danger" className="text-small">
          {error}
        </Notice>
      ) : null}
    </div>
  )
}

function PendingRequests({ write }: { write: Gate }) {
  const pending = useApprovals((s) => s.pending)
  const { entries, done } = usePresence(pending, (item) => item.id)
  const [refreshing, setRefreshing] = useState(false)

  // Events keep the list live; this re-reads the queue on demand.
  const refresh = async () => {
    if (refreshing) return
    setRefreshing(true)
    try {
      await approvalMonitor.pollNow()
    } finally {
      setRefreshing(false)
    }
  }

  return (
    <section aria-labelledby="approvals-pending" className="flex flex-col gap-3">
      <SectionHeader
        id="approvals-pending"
        title={
          pending.length
            ? tPlural('webSetAccess.apPendingCount', pending.length)
            : t('webSetAccess.apPendingTitle')
        }
        icon={pending.length ? <StatusDot tone="warn" live className="size-2" /> : <Inbox />}
        actions={
          <Button size="sm" variant="outline" disabled={refreshing} onClick={() => void refresh()}>
            <RefreshCw className={refreshing ? 'animate-spin' : undefined} aria-hidden />
            {t('webSetAccess.apRefresh')}
          </Button>
        }
      />
      <GateReason gate={write} />
      {entries.length === 0 ? (
        <EmptyState
          className="set-card py-8"
          icon={<CheckCheck />}
          size="sm"
          title={t('webSetAccess.apEmptyTitle')}
          description={t('webSetAccess.apEmptyBody')}
        />
      ) : (
        <Steady still>
          <div className="req-panel">
            {entries.map(({ item, leaving, late }) => {
              const full = approvalCardDetail(item)
              return (
                <div
                  key={item.id}
                  className={leaving ? 'anim-leave' : late ? 'anim-fade-in' : undefined}
                  aria-hidden={leaving || undefined}
                  inert={leaving}
                  onAnimationEnd={(e) => {
                    if (leaving && e.target === e.currentTarget) done(item.id)
                  }}
                >
                  <ul role="list">
                    <ApprovalCard item={item} />
                  </ul>
                  {full ? (
                    <Disclosure
                      className="req-more-args text-small"
                      summary={t('webSetAccess.apFullArgs')}
                      bodyClassName="pt-1"
                    >
                      <pre
                        tabIndex={0}
                        className="well max-h-96 overflow-auto p-3 font-mono text-small whitespace-pre-wrap"
                      >
                        {full}
                      </pre>
                    </Disclosure>
                  ) : null}
                </div>
              )
            })}
          </div>
        </Steady>
      )}
    </section>
  )
}

export function ApprovalsSection() {
  const editor = useConfigEditor()
  const write = useWriteGate()

  useRegisterFields('approvals', [
    { id: MODE_PATH, label: t('webSetAccess.apModeTitle') },
    { id: 'setup.auto_apply', label: t('webSetup.autoApplyLabel') },
    { id: 'approvals.remembered', label: t('webSetup.rememberedHeading') },
  ])

  // The monitor publishes the pending list; refresh on entry.
  useEffect(() => {
    void approvalMonitor.pollNow()
  }, [])

  const configDisabled = !editor.ready || write.disabled

  return (
    <div className="flex flex-col gap-6">
      <PermissionModeSetting editor={editor} write={write} disabled={configDisabled} />
      <section aria-labelledby="approvals-setup" className="set-card flex flex-col pb-2">
        <CardHeader
          headingId="approvals-setup"
          title={t('webSetup.autoApplyTitle')}
          description={t('webSetup.autoApplyLabel')}
          icon={<Zap />}
        />
        <AutoApplySetting editor={editor} disabled={configDisabled} />
        <ConfigField
          editor={editor}
          path="setup.console_remember_days"
          label={t('webSetup.rememberDaysLabel')}
          help={t('webSetup.rememberDaysHelp')}
          type={{ kind: 'number' }}
          disabled={configDisabled}
        />
      </section>
      <section aria-labelledby="approvals-remembered" className="set-card flex flex-col gap-2 pb-3">
        <CardHeader
          headingId="approvals-remembered"
          title={t('webSetup.rememberedHeading')}
          icon={<ShieldCheck />}
        />
        <Suspense fallback={null}>
          <RememberedBrowsers />
        </Suspense>
      </section>
      <PendingRequests write={write} />
      <SaveBar editor={editor} />
    </div>
  )
}
