import { ChevronRight, ExternalLink, Eye, EyeOff, Plug, Server, Terminal } from 'lucide-react'
import { useId, useRef, useState } from 'react'
import { t as shared } from '@/i18n'
import { ModalShell } from '@/components/ModalShell'
import {
  createServerDraft,
  transportLabel,
  validateServerDraft,
  type McpDraftErrors,
  type McpServerDraft,
  type McpTransport,
} from '@/views/mcp/logic'
import { MCP_PRESETS, presetDraft, presetFor } from '@/views/mcp/presets'
import { Button } from '~/components/ui/button'
import { Switch } from '~/components/ui/switch'
import { t, type MessageKey } from '~/i18n'
import { desktopApi } from '~/lib/desktop-api'
import { DiscardDialog } from '../panes/AgentSheet'
import { keepFocus } from '../panes/focus'
import { Choices, Notice } from '../parts'
import { applyDraft, stagedServer, type McpDraft, type McpSettings } from './logic'
import { checkMore, moreOf, type McpMore, type McpMoreErrors } from './more'

export interface McpForm {
  draft: McpServerDraft
  more: McpMore
  /** What applying it changes: a saved server, one that waits for Save, or (null) a new one. */
  target: { kind: 'saved'; name: string } | { kind: 'added'; index: number } | null
  /** The configuration the form was opened on. */
  revision: string | null
}

type FormErrors = McpDraftErrors & McpMoreErrors

const CUSTOM = 'custom'
const TRANSPORTS: readonly McpTransport[] = ['streamable_http', 'sse', 'stdio']

const fillName = (key: MessageKey, name: string) => t(key).replace('{name}', () => name)

/**
 * What is wrong with the form: the console's own rules, and those of a staged
 * list. A name is free once no saved server has it, and a server is not
 * renamed in the save that removes another (`draftProblem`).
 */
function check(form: McpForm, saved: McpSettings, staged: McpDraft): FormErrors {
  const { draft, more, target } = form
  const others = [
    ...saved.servers
      .filter((s) => !(target?.kind === 'saved' && target.name === s.name))
      .map((s) => stagedServer(s, staged)),
    ...staged.added.filter((_, i) => !(target?.kind === 'added' && target.index === i)),
  ]
  const errors: FormErrors = {
    ...validateServerDraft({ ...draft, originalName: null }, others),
    ...checkMore(more, draft),
  }
  // A local program has no headers, and the field is not on screen then.
  if (draft.transport === 'stdio') delete errors.headers
  if (errors.name) return errors
  const name = draft.name.trim()
  const own = target?.kind === 'saved' ? target.name : null
  if (name !== own && saved.servers.some((s) => s.name === name)) {
    return { ...errors, name: t('settings.mcp.field.name.saved') }
  }
  if (own !== null && name !== own && staged.removed.length > 0) {
    return { ...errors, name: t('settings.mcp.field.name.mixed') }
  }
  return errors
}

/**
 * Add or edit one server, in the posture of the agent sheet. Applying it only
 * stages the entry on the page; the shared draft carries what the form does
 * not show.
 */
export function McpSheet({
  form: opened,
  saved,
  staged,
  toolNames,
  onClose,
  onApply,
}: {
  form: McpForm
  saved: McpSettings
  staged: McpDraft
  /** The tools a saved server has registered, by the server's own names. */
  toolNames: (server: string) => string[]
  onClose: () => void
  onApply: (form: McpForm) => void
}) {
  const id = useId()
  const frameRef = useRef<HTMLDivElement>(null)
  const beforeDiscard = useRef<HTMLElement | null>(null)
  const adding = opened.target === null
  const [form, setForm] = useState(opened)
  const [errors, setErrors] = useState<FormErrors>({})
  const [shown, setShown] = useState({ headers: false, env: false })
  const [discarding, setDiscarding] = useState(false)
  const [choice, setChoice] = useState(CUSTOM)
  // What was typed under each choice, so looking at another one loses nothing.
  const [forms, setForms] = useState<Record<string, { filled: McpForm; blank: McpForm }>>({})
  const [blank, setBlank] = useState(opened)

  const { draft, more, target } = form
  const tools = target?.kind === 'saved' ? toolNames(target.name) : []
  const http = draft.transport !== 'stdio'
  const preset = presetFor(draft) ?? MCP_PRESETS.find((p) => p.id === choice)
  const existing = adding && target !== null ? draft.originalName : null
  const gone =
    target?.kind === 'saved' && !saved.servers.some((server) => server.name === target.name)
  const dirty =
    form !== blank || Object.values(forms).some(({ filled, blank: start }) => filled !== start)

  function update<K extends keyof McpServerDraft>(key: K, value: McpServerDraft[K]) {
    setForm((f) => ({ ...f, draft: { ...f.draft, [key]: value } }))
    setErrors((all) => ({ ...all, [key]: undefined }))
  }

  function updateMore<K extends keyof McpMore>(key: K, value: McpMore[K]) {
    setForm((f) => ({ ...f, more: { ...f.more, [key]: value } }))
    setErrors((all) => ({ ...all, [key]: undefined }))
  }

  function choose(next: string) {
    if (next === choice) return
    setForms({ ...forms, [choice]: { filled: form, blank } })
    setChoice(next)
    setErrors({})
    const kept = forms[next]
    if (kept) {
      setForm(kept.filled)
      setBlank(kept.blank)
      return
    }
    const start = MCP_PRESETS.find((p) => p.id === next)
    const effective = applyDraft(saved, staged).servers
    const filled = start ? presetDraft(start, effective) : createServerDraft()
    const fresh: McpForm = {
      draft: filled,
      more: moreOf(filled.source),
      target: null,
      revision: opened.revision,
    }
    if (filled.originalName !== null) {
      const name = filled.originalName
      const index = staged.added.findIndex((s) => s.name === name)
      const owner = saved.servers.find((s) => stagedServer(s, staged).name === name)
      fresh.target =
        index >= 0 ? { kind: 'added', index } : owner ? { kind: 'saved', name: owner.name } : null
    }
    setForm(fresh)
    setBlank(fresh)
  }

  function submit(e: React.FormEvent) {
    e.preventDefault()
    if (gone) return
    const found = check(form, saved, staged)
    setErrors(found)
    if (Object.values(found).some(Boolean)) {
      window.setTimeout(
        () => frameRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus(),
        0,
      )
      return
    }
    onApply(form)
  }

  function requestClose() {
    if (!dirty) return onClose()
    beforeDiscard.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null
    setDiscarding(true)
  }

  const field = (key: keyof FormErrors, help?: MessageKey) => ({
    id: `${id}-${key}`,
    'data-invalid': errors[key] ? 'true' : undefined,
    'aria-invalid': errors[key] ? true : undefined,
    'aria-describedby': errors[key] || help ? `${id}-${key}-note` : undefined,
    autoComplete: 'off',
    spellCheck: false,
  })
  const wrap = (
    key: keyof FormErrors,
    label: MessageKey,
    control: React.ReactNode,
    { help, wide }: { help?: MessageKey; wide?: boolean } = {},
  ) => (
    <div className="mac-field chn-field" data-wide={wide ? 'true' : undefined}>
      <label className="mac-label" htmlFor={`${id}-${key}`}>
        {t(label)}
      </label>
      {control}
      {errors[key] ? (
        <span id={`${id}-${key}-note`} className="stg-error" role="alert">
          {errors[key]}
        </span>
      ) : help ? (
        <span id={`${id}-${key}-note`} className="mac-help">
          {t(help)}
        </span>
      ) : null}
    </div>
  )
  // Headers and variables often carry a key, so they are dots until asked for.
  const secret = (
    key: 'headers' | 'env',
    label: MessageKey,
    help: MessageKey,
    value: string,
    onChange: (value: string) => void,
  ) =>
    wrap(
      key,
      label,
      <div className="mcp-secret">
        <textarea
          {...field(key, help)}
          className="mac-textarea"
          data-mono="true"
          data-hidden={shown[key] ? undefined : 'true'}
          rows={4}
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
        <Button
          variant="ghost"
          size="icon"
          aria-pressed={shown[key]}
          aria-label={t(`settings.mcp.field.${key}.${shown[key] ? 'hide' : 'show'}`)}
          onClick={() => setShown((all) => ({ ...all, [key]: !all[key] }))}
        >
          {shown[key] ? (
            <EyeOff className="size-3.5" strokeWidth={2} aria-hidden />
          ) : (
            <Eye className="size-3.5" strokeWidth={2} aria-hidden />
          )}
        </Button>
      </div>,
      { help, wide: true },
    )
  const patterns = (key: 'include' | 'exclude') =>
    wrap(
      key,
      `settings.mcp.field.${key}`,
      <textarea
        {...field(key, `settings.mcp.field.${key}.help`)}
        className="mac-textarea"
        data-mono="true"
        rows={3}
        value={more[key]}
        onChange={(e) => updateMore(key, e.target.value)}
      />,
      { help: `settings.mcp.field.${key}.help` },
    )
  const Icon = http ? Server : Terminal

  return (
    <ModalShell
      role="dialog"
      labelledBy={`${id}-title`}
      describedBy={`${id}-body`}
      onClose={requestClose}
      overlayClassName="chn-sheet__overlay"
      className="chn-sheet agt-sheet"
    >
      <form
        className="chn-sheet__frame"
        onSubmit={submit}
        noValidate
        inert={discarding ? true : undefined}
        aria-hidden={discarding ? true : undefined}
      >
        <header className="chn-sheet__head">
          <span className="agt-glyph" data-size="lg" aria-hidden>
            <Icon strokeWidth={1.75} />
          </span>
          <div>
            <h2 id={`${id}-title`}>
              {adding
                ? t('settings.mcp.sheet.add')
                : fillName('settings.mcp.sheet.edit', opened.draft.originalName ?? '')}
            </h2>
            <p id={`${id}-body`}>{t('settings.mcp.sheet.blurb')}</p>
          </div>
        </header>

        <div className="chn-sheet__body mcp-sheet" ref={frameRef}>
          {adding ? (
            <Choices
              label={t('settings.mcp.preset')}
              value={choice}
              onChange={choose}
              options={[
                {
                  value: CUSTOM,
                  title: t('settings.mcp.preset.custom'),
                  blurb: t('settings.mcp.preset.custom.blurb'),
                  icon: <Plug strokeWidth={1.75} aria-hidden />,
                },
                ...MCP_PRESETS.map((p) => ({
                  value: p.id,
                  title: shared(p.titleKey),
                  blurb: shared(p.purposeKey),
                  icon: <img src={p.icon} alt="" />,
                })),
              ]}
            />
          ) : null}
          {preset ? (
            <Notice
              tone={preset.riskKey ? 'warn' : 'info'}
              action={
                <Button onClick={() => void desktopApi().app.openExternal(preset.helpUrl)}>
                  <ExternalLink className="size-3.5" strokeWidth={2} aria-hidden />
                  {t('settings.mcp.preset.guide')}
                </Button>
              }
            >
              {[
                preset.riskKey ? shared(preset.riskKey) : '',
                preset.auth === 'oauth' ? t('settings.mcp.preset.oauth') : '',
              ]
                .filter(Boolean)
                .join(' ')}
            </Notice>
          ) : null}
          {existing !== null ? (
            <Notice tone="info">{fillName('settings.mcp.preset.existing', existing)}</Notice>
          ) : null}

          <div className="chn-fields">
            {wrap(
              'name',
              'settings.mcp.field.name',
              <input
                {...field('name', 'settings.mcp.field.name.help')}
                className="mac-input"
                value={draft.name}
                maxLength={64}
                onChange={(e) => update('name', e.target.value)}
              />,
              { help: 'settings.mcp.field.name.help' },
            )}
            <div className="mac-field chn-field">
              <label className="mac-label" htmlFor={`${id}-transport`}>
                {t('settings.mcp.field.transport')}
              </label>
              <select
                id={`${id}-transport`}
                className="mac-select"
                value={draft.transport}
                onChange={(e) => {
                  const transport = e.target.value as McpTransport
                  setErrors({})
                  setForm((f) => ({
                    ...f,
                    draft: {
                      ...f.draft,
                      transport,
                      oauth: transport === 'streamable_http' && f.draft.oauth,
                    },
                  }))
                }}
              >
                {TRANSPORTS.map((value) => (
                  <option key={value} value={value}>
                    {transportLabel(value)}
                  </option>
                ))}
              </select>
            </div>

            {http ? (
              <>
                {wrap(
                  'url',
                  'settings.mcp.field.url',
                  <input
                    {...field('url')}
                    type="url"
                    className="mac-input"
                    data-mono="true"
                    value={draft.url}
                    placeholder="https://example.com/mcp"
                    onChange={(e) => update('url', e.target.value)}
                  />,
                  { wide: true },
                )}
                {draft.transport === 'streamable_http' ? (
                  <div className="mac-field chn-field" data-wide="true">
                    <div className="chn-field__switch">
                      <span>
                        <span className="mac-label" id={`${id}-oauth`}>
                          {t('settings.mcp.field.oauth')}
                        </span>
                        <span className="mac-help">{t('settings.mcp.field.oauth.help')}</span>
                      </span>
                      <Switch
                        checked={draft.oauth}
                        aria-labelledby={`${id}-oauth`}
                        onCheckedChange={(on) => update('oauth', on)}
                      />
                    </div>
                  </div>
                ) : null}
                {secret(
                  'headers',
                  'settings.mcp.field.headers',
                  'settings.mcp.field.headers.help',
                  draft.headers,
                  (value) => update('headers', value),
                )}
              </>
            ) : (
              <>
                {wrap(
                  'command',
                  'settings.mcp.field.command',
                  <input
                    {...field('command')}
                    className="mac-input"
                    data-mono="true"
                    value={draft.command}
                    placeholder="npx"
                    onChange={(e) => update('command', e.target.value)}
                  />,
                  { wide: true },
                )}
                {wrap(
                  'args',
                  'settings.mcp.field.args',
                  // A text area, because an argument may hold a line break.
                  <textarea
                    {...field('args', 'settings.mcp.field.args.help')}
                    className="mac-textarea"
                    data-mono="true"
                    rows={2}
                    value={draft.args}
                    onChange={(e) => update('args', e.target.value)}
                  />,
                  { help: 'settings.mcp.field.args.help', wide: true },
                )}
                {wrap(
                  'cwd',
                  'settings.mcp.field.cwd',
                  <input
                    {...field('cwd', 'settings.mcp.field.cwd.help')}
                    className="mac-input"
                    data-mono="true"
                    value={more.cwd}
                    onChange={(e) => updateMore('cwd', e.target.value)}
                  />,
                  { help: 'settings.mcp.field.cwd.help', wide: true },
                )}
                {secret(
                  'env',
                  'settings.mcp.field.env',
                  'settings.mcp.field.env.help',
                  more.env,
                  (value) => updateMore('env', value),
                )}
              </>
            )}
            {wrap(
              'timeout',
              'settings.mcp.field.timeout',
              <input
                {...field('timeout')}
                type="number"
                min={1}
                max={600}
                className="mac-input"
                value={draft.timeout}
                onChange={(e) => update('timeout', e.target.value)}
              />,
            )}
            {wrap(
              'connectTimeout',
              'settings.mcp.field.connectTimeout',
              <input
                {...field('connectTimeout', 'settings.mcp.field.connectTimeout.help')}
                type="number"
                min={1}
                max={600}
                className="mac-input"
                value={more.connectTimeout}
                onChange={(e) => updateMore('connectTimeout', e.target.value)}
              />,
              { help: 'settings.mcp.field.connectTimeout.help' },
            )}
            {wrap(
              'deferLoading',
              'settings.mcp.field.deferLoading',
              <select
                {...field('deferLoading', 'settings.mcp.field.deferLoading.help')}
                className="mac-select"
                value={more.deferLoading}
                onChange={(e) =>
                  updateMore('deferLoading', e.target.value as McpMore['deferLoading'])
                }
              >
                {(['auto', 'true', 'false'] as const).map((value) => (
                  <option key={value} value={value}>
                    {t(`settings.mcp.field.deferLoading.${value}`)}
                  </option>
                ))}
              </select>,
              { help: 'settings.mcp.field.deferLoading.help', wide: true },
            )}
            {patterns('include')}
            {patterns('exclude')}
          </div>
          <p className="mac-help">{t('settings.mcp.filter.names')}</p>
          {tools.length > 0 ? (
            <details className="stg-details">
              <summary className="stg-details__summary">
                <ChevronRight className="size-3.5" strokeWidth={2} aria-hidden />
                <span>{t('settings.mcp.filter.tools')}</span>
              </summary>
              <ul className="mcp-tools" aria-label={t('settings.mcp.filter.tools')}>
                {tools.map((name) => (
                  <li key={name}>
                    <code>{name}</code>
                  </li>
                ))}
              </ul>
            </details>
          ) : null}
          {http ? null : <Notice>{t('settings.mcp.sheet.stdio')}</Notice>}
          {target === null ? null : <p className="mac-help">{t('settings.mcp.sheet.kept')}</p>}
        </div>

        <footer className="chn-sheet__foot">
          <div className="chn-sheet__feedback" aria-live="polite">
            {gone ? (
              <span className="chn-sheet__problem" role="alert">
                {t('settings.mcp.sheet.gone')}
              </span>
            ) : null}
          </div>
          <div className="chn-sheet__buttons">
            <Button onClick={requestClose}>{t('settings.mcp.sheet.cancel')}</Button>
            <Button type="submit" variant="primary" disabled={gone}>
              {t('settings.mcp.sheet.apply')}
            </Button>
          </div>
        </footer>
      </form>

      {discarding ? (
        <DiscardDialog
          onKeep={() => {
            setDiscarding(false)
            keepFocus(frameRef.current, () => beforeDiscard.current)
          }}
          onDiscard={() => {
            setDiscarding(false)
            onClose()
          }}
        />
      ) : null}
    </ModalShell>
  )
}
