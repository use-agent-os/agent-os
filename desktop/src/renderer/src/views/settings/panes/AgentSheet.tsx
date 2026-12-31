import { useMutation } from '@tanstack/react-query'
import { Bot, ChevronRight, LoaderCircle, Lock } from 'lucide-react'
import { useId, useRef, useState } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { ModalShell } from '@/components/ModalShell'
import { maxChildrenText, parseMaxChildren, withMaxChildren } from '@/views/agents/children'
import {
  buildUpdatePayload,
  isFormDirty,
  isNoOpUpdate,
  type AgentForm,
  type RawAgent,
} from '@/views/agents/logic'
import { Button } from '~/components/ui/button'
import { Switch } from '~/components/ui/switch'
import { t, type MessageKey } from '~/i18n'
import {
  buildCreatePayload,
  errorCode,
  errorText,
  idTaken,
  OWNER_REQUIRED,
  withTools,
} from '../agents-logic'
import { keepFocus } from './focus'

function fill(key: MessageKey, vars: Record<string, string | number>): string {
  return Object.entries(vars).reduce(
    (text, [name, value]) => text.replace(`{${name}}`, String(value)),
    t(key),
  )
}

function Field({
  label,
  help,
  value,
  onChange,
  placeholder,
  disabled,
  mono,
  wide,
  numeric,
  error,
  inputRef,
}: {
  label: string
  help?: string
  value: string
  onChange: (value: string) => void
  placeholder?: string
  disabled?: boolean
  mono?: boolean
  /** Spans both columns of the form. */
  wide?: boolean
  /** Digits on a touch keyboard. */
  numeric?: boolean
  error?: string | null
  inputRef?: React.Ref<HTMLInputElement>
}) {
  const id = useId()
  const note = error || help
  return (
    <div className="mac-field chn-field" data-wide={wide ? 'true' : undefined}>
      <label className="mac-label" htmlFor={id}>
        {label}
      </label>
      <input
        ref={inputRef}
        id={id}
        className="mac-input"
        data-mono={mono ? 'true' : undefined}
        data-invalid={error ? 'true' : undefined}
        value={value}
        placeholder={placeholder}
        disabled={disabled}
        aria-invalid={error ? true : undefined}
        aria-describedby={note ? `${id}-note` : undefined}
        inputMode={numeric ? 'numeric' : undefined}
        autoComplete="off"
        spellCheck={false}
        onChange={(e) => onChange(e.target.value)}
      />
      {error ? (
        <span id={`${id}-note`} className="stg-error" role="alert">
          {error}
        </span>
      ) : help ? (
        <span id={`${id}-note`} className="mac-help">
          {help}
        </span>
      ) : null}
    </div>
  )
}

/**
 * Create or edit one agent, in the posture of the channel setup sheet: the
 * few fields everyone fills first, the paths under a fold. A new agent sends
 * `agents.create` with what was filled in; an edit sends `agents.update` with
 * only the fields that changed, so a form opened before someone else's change
 * does not put the old values back.
 */
export function AgentSheet({
  mode,
  seed,
  agents,
  lockReason,
  onClose,
  onSaved,
  onRefused,
}: {
  mode: 'create' | 'edit'
  seed: AgentForm
  /** The listing, to answer a taken id before the gateway does. */
  agents: readonly RawAgent[]
  /** Why this window cannot write, when it cannot. */
  lockReason: string | null
  onClose: () => void
  onSaved: (id: string) => void
  /** The gateway refused the write because of who is asking. */
  onRefused: () => void
}) {
  const rpc = useRpc()
  const titleId = useId()
  const bodyId = useId()
  const switchId = useId()
  const creating = mode === 'create'
  const [form, setForm] = useState<AgentForm>(seed)
  const [toolsText, setToolsText] = useState(seed.tools.join(', '))
  const [idError, setIdError] = useState<string | null>(null)
  // Kept from when the sheet opened, as `seed` is: the list may refetch under it.
  const [maxChildrenSeed] = useState(() =>
    maxChildrenText(creating ? undefined : agents.find((a) => a.id === seed.id)),
  )
  const [maxChildren, setMaxChildren] = useState(maxChildrenSeed)
  const [maxChildrenError, setMaxChildrenError] = useState<string | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [confirmDiscard, setConfirmDiscard] = useState(false)
  const idRef = useRef<HTMLInputElement>(null)
  const maxChildrenRef = useRef<HTMLInputElement>(null)
  const frameRef = useRef<HTMLDivElement>(null)
  // Where focus was when the discard question opened: making the form inert
  // drops it to <body>, where Escape reaches no handler.
  const beforeDiscard = useRef<HTMLElement | null>(null)

  const current = withTools(form, toolsText)
  const maxChildrenChanged = maxChildren.trim() !== maxChildrenSeed
  const dirty = isFormDirty(seed, current) || maxChildrenChanged

  function set<K extends keyof AgentForm>(key: K, value: AgentForm[K]) {
    setForm((f) => ({ ...f, [key]: value }))
    setProblem(null)
    setNote(null)
  }

  const save = useMutation({
    mutationFn: async ({
      payload,
      limit,
    }: {
      payload: Record<string, unknown>
      /** The new limit; `undefined` when it was left alone. */
      limit: number | null | undefined
    }) => {
      const method = creating ? 'agents.create' : 'agents.update'
      if (limit === undefined) return rpc.call(method, payload)
      if (creating) {
        return rpc.call(method, { ...payload, subagents: withMaxChildren(undefined, limit) })
      }
      // `subagents` is replaced as a whole. Read it again, so a delegate added
      // to it since this sheet opened is not put back to what it was.
      const data = await rpc.call<{ agents?: RawAgent[] }>('agents.list', {})
      const now = data?.agents?.find((a) => a.id === seed.id)
      return rpc.call(method, { ...payload, subagents: withMaxChildren(now, limit) })
    },
    onSuccess: (_data, { payload }) => {
      const id = String(payload.id)
      toast.success(
        fill(creating ? 'settings.agents.toast.created' : 'settings.agents.toast.saved', { id }),
        { id: 'stg-agents' },
      )
      onSaved(id)
    },
    onError: (error) => {
      const id = current.id.trim()
      const code = errorCode(error)
      if (code === OWNER_REQUIRED) {
        onRefused()
        setProblem(t('settings.agents.toast.refused'))
      } else if (code === 'agent.exists') {
        setIdError(fill('settings.agents.sheet.idTaken', { id }))
      } else if (code === 'agent.not_found') {
        setProblem(fill('settings.agents.sheet.notFound', { id }))
      } else if (code === 'agent.builtin_immutable') {
        setProblem(fill('settings.agents.sheet.builtin', { id }))
      } else {
        setProblem(fill('settings.agents.sheet.saveFailed', { message: errorText(error) }))
      }
      // Save greyed out while it ran, which dropped focus: back into the form.
      keepFocus(frameRef.current, () => idRef.current)
    },
  })
  const saving = save.isPending

  function submit(e: React.FormEvent) {
    e.preventDefault()
    if (saving || lockReason) return
    setProblem(null)
    setNote(null)
    const limit = parseMaxChildren(maxChildren)
    if (limit === undefined && maxChildrenChanged) {
      setMaxChildrenError(t('settings.agents.field.maxChildren.invalid'))
      maxChildrenRef.current?.focus()
      return
    }
    if (creating) {
      // Answered at once for a typo; the gateway stays the authority and its
      // refusal keeps the sheet open with what was typed.
      const id = current.id.trim()
      const refused = !id
        ? t('settings.agents.sheet.idRequired')
        : idTaken(id, agents)
          ? fill('settings.agents.sheet.idTaken', { id })
          : null
      if (refused) {
        setIdError(refused)
        idRef.current?.focus()
        return
      }
      save.mutate({ payload: buildCreatePayload(current), limit: limit ?? undefined })
      return
    }
    const payload = buildUpdatePayload(seed, current)
    if (isNoOpUpdate(payload) && !maxChildrenChanged) setNote(t('settings.agents.sheet.nothing'))
    else save.mutate({ payload, limit: maxChildrenChanged ? limit : undefined })
  }

  function requestClose() {
    if (saving) return
    if (dirty) {
      beforeDiscard.current =
        document.activeElement instanceof HTMLElement ? document.activeElement : null
      setConfirmDiscard(true)
    } else onClose()
  }

  function keepEditing() {
    setConfirmDiscard(false)
    keepFocus(frameRef.current, () => beforeDiscard.current)
  }

  const feedback = lockReason ?? problem

  return (
    <ModalShell
      role="dialog"
      labelledBy={titleId}
      describedBy={bodyId}
      onClose={requestClose}
      dismissible={!saving}
      overlayClassName="chn-sheet__overlay"
      className="chn-sheet agt-sheet"
    >
      <form
        className="chn-sheet__frame"
        onSubmit={submit}
        noValidate
        inert={confirmDiscard ? true : undefined}
        aria-hidden={confirmDiscard ? true : undefined}
      >
        <header className="chn-sheet__head">
          <span className="agt-glyph" data-size="lg" aria-hidden>
            <Bot strokeWidth={1.75} />
          </span>
          <div>
            <h2 id={titleId}>
              {creating
                ? t('settings.agents.sheet.new')
                : fill('settings.agents.sheet.edit', { id: seed.id })}
            </h2>
            <p id={bodyId}>
              {creating
                ? t('settings.agents.sheet.new.blurb')
                : t('settings.agents.sheet.edit.blurb')}
            </p>
          </div>
        </header>

        <div className="chn-sheet__body" ref={frameRef}>
          <div className="chn-fields">
            <Field
              inputRef={idRef}
              label={t('settings.agents.field.id')}
              help={
                creating ? t('settings.agents.field.id.help') : t('settings.agents.field.id.locked')
              }
              value={form.id}
              placeholder={t('settings.agents.field.id.placeholder')}
              disabled={!creating || saving}
              mono
              error={idError}
              onChange={(value) => {
                set('id', value)
                setIdError(null)
              }}
            />
            <Field
              label={t('settings.agents.field.name')}
              value={form.name}
              placeholder={t('settings.agents.field.name.placeholder')}
              disabled={saving}
              onChange={(value) => set('name', value)}
            />
            <Field
              wide
              label={t('settings.agents.field.description')}
              value={form.description}
              placeholder={t('settings.agents.field.description.placeholder')}
              disabled={saving}
              onChange={(value) => set('description', value)}
            />
            <Field
              mono
              label={t('settings.agents.field.provider')}
              help={t('settings.agents.field.provider.help')}
              value={form.provider}
              placeholder={t('settings.agents.field.gateway')}
              disabled={saving}
              onChange={(value) => set('provider', value)}
            />
            <Field
              mono
              label={t('settings.agents.field.model')}
              help={t('settings.agents.field.model.help')}
              value={form.model}
              placeholder={form.provider.trim() ? undefined : t('settings.agents.field.gateway')}
              disabled={saving}
              onChange={(value) => set('model', value)}
            />
            <Field
              wide
              mono
              label={t('settings.agents.field.tools')}
              help={t('settings.agents.field.tools.help')}
              value={toolsText}
              placeholder={t('settings.agents.field.tools.placeholder')}
              disabled={saving}
              onChange={(value) => {
                setToolsText(value)
                setProblem(null)
                setNote(null)
              }}
            />
            <Field
              inputRef={maxChildrenRef}
              wide
              numeric
              label={t('settings.agents.field.maxChildren')}
              help={t('settings.agents.field.maxChildren.help')}
              value={maxChildren}
              placeholder={t('settings.agents.field.gateway')}
              disabled={saving}
              error={maxChildrenError}
              onChange={(value) => {
                setMaxChildren(value)
                setMaxChildrenError(null)
                setProblem(null)
                setNote(null)
              }}
            />
            <div className="mac-field chn-field" data-wide="true">
              <div className="chn-field__switch">
                <span>
                  <span className="mac-label" id={switchId}>
                    {t('settings.agents.field.enabled')}
                  </span>
                  <span className="mac-help">{t('settings.agents.field.enabled.help')}</span>
                </span>
                <Switch
                  checked={form.enabled}
                  disabled={saving}
                  aria-labelledby={switchId}
                  onCheckedChange={(value) => set('enabled', value)}
                />
              </div>
            </div>
          </div>

          <details className="stg-details chn-advanced">
            <summary className="stg-details__summary chn-advanced__summary">
              <ChevronRight className="size-3.5" strokeWidth={2} aria-hidden />
              <span>{t('settings.agents.sheet.advanced')}</span>
            </summary>
            <div className="chn-fields">
              <Field
                wide
                mono
                label={t('settings.agents.field.workspace')}
                help={t('settings.agents.field.workspace.help')}
                value={form.workspace}
                placeholder={t('settings.agents.field.workspace.placeholder')}
                disabled={saving}
                onChange={(value) => set('workspace', value)}
              />
              <Field
                wide
                mono
                label={t('settings.agents.field.agentDir')}
                value={form.agentDir}
                placeholder={t('settings.agents.field.agentDir.placeholder')}
                disabled={saving}
                onChange={(value) => set('agentDir', value)}
              />
            </div>
          </details>
        </div>

        <footer className="chn-sheet__foot">
          <div className="chn-sheet__feedback" aria-live="polite">
            {feedback ? (
              <span className="chn-sheet__problem" role="alert">
                {lockReason ? <Lock className="size-3" strokeWidth={2} aria-hidden /> : null}
                {feedback}
              </span>
            ) : note ? (
              <span className="chn-sheet__note" role="status">
                {note}
              </span>
            ) : null}
          </div>
          <div className="chn-sheet__buttons">
            <Button disabled={saving} onClick={requestClose}>
              {t('settings.agents.sheet.cancel')}
            </Button>
            <Button type="submit" variant="primary" disabled={saving || lockReason !== null}>
              {saving ? (
                <>
                  <LoaderCircle className="stg-spin size-3.5" strokeWidth={2} aria-hidden />
                  {t('settings.agents.sheet.saving')}
                </>
              ) : creating ? (
                t('settings.agents.sheet.create')
              ) : (
                t('settings.agents.sheet.save')
              )}
            </Button>
          </div>
        </footer>
      </form>

      {confirmDiscard ? (
        <DiscardDialog
          onKeep={keepEditing}
          onDiscard={() => {
            setConfirmDiscard(false)
            onClose()
          }}
        />
      ) : null}
    </ModalShell>
  )
}

export function DiscardDialog({
  onKeep,
  onDiscard,
}: {
  onKeep: () => void
  onDiscard: () => void
}) {
  const titleId = useId()
  const bodyId = useId()
  return (
    <ModalShell
      role="alertdialog"
      labelledBy={titleId}
      describedBy={bodyId}
      onClose={onKeep}
      overlayClassName="stg-confirm__overlay"
      className="stg-confirm"
    >
      <h2 id={titleId}>{t('settings.agents.sheet.discard.title')}</h2>
      <p id={bodyId}>{t('settings.agents.sheet.discard.body')}</p>
      <div className="stg-confirm__actions">
        <Button onClick={onKeep}>{t('settings.agents.sheet.discard.keep')}</Button>
        <Button variant="danger" onClick={onDiscard}>
          {t('settings.agents.sheet.discard.confirm')}
        </Button>
      </div>
    </ModalShell>
  )
}
