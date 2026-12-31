import { ArrowUpCircle, ChevronsUpDown, Keyboard, Monitor, Moon, Settings, Sun } from 'lucide-react'
import { useRpc } from '@/app/providers'
import { useShortcutOverlay } from '@/components/KeyboardShortcuts'
import { t } from '@/i18n'
import '@/i18n/en/webConnection'
import '@/i18n/en/webShell'
import {
  truthActionLabel,
  truthFreshnessLabel,
  truthReasonLabel,
  truthStateLabel,
  truthTone,
  type TruthAction,
} from '@/lib/runtime-truth'
import { cn } from '@/lib/utils'
import { useTheme, type ThemePreference } from '@/stores/theme'
import { Button } from '@/web/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/web/components/ui/dropdown-menu'
import { useMenuNavigate } from './phone-page'
import { RailTip } from './RailLink'
import { useUpdateCheck } from './updates'
import { useDisplayedTruth } from './use-displayed-connection'

const TONE_CLASS = {
  ok: 'text-ok',
  warn: 'text-warn',
  danger: 'text-danger',
  dim: 'text-text-muted',
} as const

/**
 * The status/account menu at the foot of the rail, a row in the phone's More
 * (connection spec "Connection status indicator"): the runtime truth state and
 * its freshness, the reason, exactly one recovery action, plus theme,
 * shortcuts, settings and update status.
 */
export function StatusMenu({ row = false }: { row?: boolean }) {
  const truth = useDisplayedTruth()
  const rpc = useRpc()
  const navigate = useMenuNavigate()
  const preference = useTheme((s) => s.preference)
  const setPreference = useTheme((s) => s.setPreference)
  const overview = useShortcutOverlay()
  const update = useUpdateCheck()
  const state = truthStateLabel(truth.state)
  const freshness = truthFreshnessLabel(truth)
  const label = `${t('webShell.railStatus')}: ${state}`
  const tone = truthTone(truth.state)

  const recover = (action: TruthAction) => {
    if (action === 'retry_connection' || action === 'start_gateway') rpc.reconnect({ force: true })
    else if (action === 'open_inbox') navigate('/inbox')
    else navigate('/settings/health')
  }

  const mark = (
    <span
      aria-hidden
      className={cn(
        'relative grid size-5 place-items-center rounded-full bg-current/15',
        TONE_CLASS[tone],
      )}
    >
      <span
        data-status-icon
        data-live={tone === 'warn' || undefined}
        className={cn('status-dot size-2', tone === 'warn' && 'motion-status')}
      />
      {update.available ? (
        <span className="absolute -top-1 -right-1 size-2 rounded-full bg-info" />
      ) : null}
    </span>
  )

  return (
    <DropdownMenu>
      {row ? (
        <DropdownMenuTrigger data-truth-state={truth.state} className="more-row press">
          {mark}
          <span className="min-w-0 flex-1 truncate">{label}</span>
          <ChevronsUpDown aria-hidden />
        </DropdownMenuTrigger>
      ) : (
        <RailTip label={`${state} · ${freshness}`}>
          <DropdownMenuTrigger asChild>
            <Button
              variant="ghost"
              size="icon"
              aria-label={label}
              data-truth-state={truth.state}
              className="rail-item"
            >
              {mark}
            </Button>
          </DropdownMenuTrigger>
        </RailTip>
      )}
      <DropdownMenuContent
        side={row ? 'top' : 'right'}
        align={row ? 'start' : 'end'}
        sideOffset={8}
        collisionPadding={8}
        className="chat-menu w-72"
      >
        <div
          className="mb-1 flex gap-2.5 rounded-md border border-border bg-surface-2 px-2.5 py-2 shadow-highlight"
          data-testid="truth-summary"
        >
          <span aria-hidden className={cn('mt-1.5 flex', TONE_CLASS[tone])}>
            <span className="status-dot size-2" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="font-semibold">{state}</p>
            <p className="text-small text-text-muted">{freshness}</p>
            <p className="mt-1 text-small text-pretty">{truthReasonLabel(truth)}</p>
          </div>
        </div>
        <DropdownMenuItem onSelect={() => recover(truth.action)}>
          {truthActionLabel(truth.action)}
        </DropdownMenuItem>
        {update.available ? (
          <DropdownMenuItem onSelect={() => navigate('/settings/updates')}>
            <ArrowUpCircle aria-hidden />
            {t('webConnection.updateAvailable')}
          </DropdownMenuItem>
        ) : null}
        <DropdownMenuSeparator />
        <DropdownMenuLabel>{t('webShell.themeLabel')}</DropdownMenuLabel>
        <DropdownMenuRadioGroup
          value={preference}
          onValueChange={(v) => setPreference(v as ThemePreference)}
        >
          <DropdownMenuRadioItem value="system">
            <Monitor aria-hidden />
            {t('webShell.themeSystem')}
          </DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="light">
            <Sun aria-hidden />
            {t('webShell.themeLight')}
          </DropdownMenuRadioItem>
          <DropdownMenuRadioItem value="dark">
            <Moon aria-hidden />
            {t('webShell.themeDark')}
          </DropdownMenuRadioItem>
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => overview.open()}>
          <Keyboard aria-hidden />
          {t('webShell.shortcutsOpen')}
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => navigate('/settings')}>
          <Settings aria-hidden />
          {t('webShell.openSettings')}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
