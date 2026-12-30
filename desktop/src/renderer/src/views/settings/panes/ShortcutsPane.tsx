import { QUICK_ASK_KEYCAPS } from '@shared/quick-ask'
import { t, type MessageKey } from '~/i18n'
import { useSettings } from '~/stores/settings'
import { useGitHubOffered } from '~/views/github/use-github-sync'
import { Card, Head } from '../parts'

interface Shortcut {
  keys: readonly string[]
  label: MessageKey
}

// Same keys as the Claude desktop app wherever the action is shared; the
// AgentOS-only sheets (skills, jobs, trading) keep their own.
const APP: readonly Shortcut[] = [
  { keys: ['⌘', 'N'], label: 'settings.shortcuts.newSession' },
  { keys: ['⌘', ','], label: 'settings.shortcuts.settings' },
  { keys: ['⌘', '/'], label: 'settings.shortcuts.shortcutsList' },
  { keys: ['⌘', 'B'], label: 'settings.shortcuts.toggleSidebar' },
  { keys: ['⌘', '⇧', 'K'], label: 'settings.shortcuts.search' },
  { keys: ['⌘', '['], label: 'settings.shortcuts.back' },
  { keys: ['⌘', ']'], label: 'settings.shortcuts.forward' },
  { keys: ['⌘', '⇧', '['], label: 'settings.shortcuts.previousSession' },
  { keys: ['⌘', '⇧', ']'], label: 'settings.shortcuts.nextSession' },
  { keys: ['⌘', '\\'], label: 'settings.shortcuts.workspacePanel' },
  { keys: ['⌘', '⇧', 'F'], label: 'settings.shortcuts.files' },
  { keys: ['⌘', '⇧', 'B'], label: 'settings.shortcuts.browser' },
  { keys: ['⌘', '⇧', 'S'], label: 'settings.shortcuts.skills' },
  { keys: ['⌘', '⇧', 'J'], label: 'settings.shortcuts.jobs' },
  { keys: ['⌘', '⇧', 'T'], label: 'settings.shortcuts.trading' },
  { keys: ['⌘', '⇧', 'G'], label: 'settings.shortcuts.github' },
  { keys: ['⌘', '+'], label: 'settings.shortcuts.zoomIn' },
  { keys: ['⌘', '−'], label: 'settings.shortcuts.zoomOut' },
  { keys: ['⌘', '0'], label: 'settings.shortcuts.zoomReset' },
  { keys: ['esc'], label: 'settings.shortcuts.closeSheet' },
]

const CHAT: readonly Shortcut[] = [
  { keys: ['⌘', '⇧', 'O'], label: 'settings.shortcuts.newChat' },
  { keys: ['⌘', 'J'], label: 'settings.shortcuts.switchAgent' },
  { keys: ['esc'], label: 'settings.shortcuts.abort' },
]

// ⌘↵ presses the action of whatever trade surface has focus (cmd-enter.ts).
const TRADE: readonly Shortcut[] = [{ keys: ['⌘', '↩'], label: 'settings.shortcuts.tradeCommit' }]

/** The keys the app answers to. Static on purpose: nothing here is rebindable. */
export function ShortcutsPane() {
  const enterToSend = useSettings((s) => s.settings.general.enterToSend)
  const quickAsk = useSettings((s) => s.settings.quickAsk)
  // The Quick Ask key is the one chosen in Settings › Behaviour, listed first
  // since it is the one key that works from any app.
  const github = useGitHubOffered()
  // ⇧⌘G does nothing on a gateway without GitHub work, so it is not listed there.
  const fixed = github ? APP : APP.filter((row) => row.label !== 'settings.shortcuts.github')
  const app: readonly Shortcut[] = quickAsk.enabled
    ? [
        { keys: QUICK_ASK_KEYCAPS[quickAsk.shortcut], label: 'settings.shortcuts.quickAsk' },
        ...fixed,
      ]
    : fixed
  const composer: readonly Shortcut[] = [
    enterToSend
      ? { keys: ['↩'], label: 'settings.shortcuts.send' }
      : { keys: ['⌘', '↩'], label: 'settings.shortcuts.send' },
    enterToSend
      ? { keys: ['⇧', '↩'], label: 'settings.shortcuts.newline' }
      : { keys: ['↩'], label: 'settings.shortcuts.newline' },
    { keys: ['↑', '↓'], label: 'settings.shortcuts.history' },
    { keys: ['/'], label: 'settings.shortcuts.slash' },
  ]

  return (
    <>
      <Head title={t('settings.section.shortcuts')} blurb={t('settings.section.shortcuts.blurb')} />
      <KeyGroup title={t('settings.shortcuts.app')} rows={app} />
      <KeyGroup title={t('settings.shortcuts.chat')} rows={CHAT} />
      <KeyGroup title={t('settings.shortcuts.composer')} rows={composer} />
      <KeyGroup title={t('settings.shortcuts.trade')} rows={TRADE} />
    </>
  )
}

function KeyGroup({ title, rows }: { title: string; rows: readonly Shortcut[] }) {
  return (
    <Card title={title}>
      <div className="stg-keys">
        {rows.map((row) => (
          <div key={row.label} className="stg-keys__row">
            <span>{t(row.label)}</span>
            <span className="stg-keys__combo" aria-label={row.keys.join(' ')}>
              {row.keys.map((k, i) => (
                <kbd key={`${k}-${i}`} className="kbd">
                  {k}
                </kbd>
              ))}
            </span>
          </div>
        ))}
      </div>
    </Card>
  )
}
