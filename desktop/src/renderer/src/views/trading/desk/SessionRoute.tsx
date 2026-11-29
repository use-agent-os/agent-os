import { useCallback, useState } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router'
import { sessionPath } from '~/components/sidebar/SessionRow'
import { canonicalSessionKey } from '@/views/chat/logic'
import { useGateway } from '~/stores/gateway'
import { ChatView } from '~/views/chat/ChatView'
import { t } from '~/i18n'
import { useWorkspaceDockSite, WorkspaceSide } from '~/views/workspace/WorkspacePanel'
import { TradingView } from '../TradingView'
import { deriveMode, type DeskMode } from './mode-logic'
import { useDeskFrame } from './TradingDesk'
import { useDeskToggle } from './useDeskToggle'
import { useEntrance } from './useEntrance'

/**
 * `/sessions/:key?` in both of its lives. The mode is not a flag: it is
 * derived from whether the open session is one of the desk's. Chat mode is the
 * ordinary conversation with the pill in its strip; Trading mode is the same
 * ChatView — same tree position, same composer node — handed the desk's
 * instruments, with the BOOK beside it. In Chat mode the workspace panel's
 * column takes the BOOK's place beside the chat. Switching is a navigation, and
 * entering Trading plays the one choreographed entrance, then stillness.
 */
export function SessionRoute() {
  const { key: rawParam } = useParams()
  const location = useLocation()
  const navigate = useNavigate()
  const paramKey = rawParam ? canonicalSessionKey(decodeURIComponent(rawParam)) : ''
  const mode: DeskMode = deriveMode(paramKey)
  const requested = Boolean((location.state as { enterDesk?: boolean } | null)?.enterDesk)
  const { toggle } = useDeskToggle()
  const onSwitchMode = useCallback(
    (next: DeskMode) => {
      if (next !== mode) toggle()
    },
    [mode, toggle],
  )

  const [sessionPending, setSessionPending] = useState(0)
  const { enter } = useEntrance({ mode, still: sessionPending > 0, requested })
  const gatewayRunning = useGateway((s) => s.status.state === 'running')
  const active = mode === 'trading' && gatewayRunning
  // In Chat mode the chat's session actions sit on the strip, right of the
  // pill, instead of on a row of their own under it. At the desk the strip
  // is the desk's, and they stay above the chat column.
  const [sessionSlot, setSessionSlot] = useState<HTMLDivElement | null>(null)
  const { frameRef, ...frame } = useDeskFrame({
    sessionKey: paramKey,
    mode,
    active,
    entering: enter === 'trading',
    onSwitchMode,
    onSessionPending: setSessionPending,
    sessionSlot: setSessionSlot,
  })
  // In Chat mode the workspace panel can sit beside the conversation: the
  // body is its frame, measured so the layout can pick side or sheet. At the
  // desk the BOOK has that place, and the panel is a sheet.
  const chatMode = mode === 'chat'
  const dockSite = useWorkspaceDockSite(chatMode)
  const bodyRef = useCallback(
    (el: HTMLDivElement | null) => {
      frameRef.current = el
      dockSite(el)
    },
    [frameRef, dockSite],
  )

  return (
    <div
      className="mode-shell"
      data-mode={mode}
      data-enter={enter ?? undefined}
      data-testid="mode-shell"
    >
      {frame.strip}
      {/* The full desk carries its own gate states; the frame's banner would say it twice. */}
      {active && frame.fullDesk ? null : frame.banner}
      {active && frame.fullDesk ? (
        <div className="trd-page__desk">
          <TradingView
            entering={enter === 'trading'}
            automations={
              frame.desk
                ? {
                    missions: frame.desk.missions,
                    sessionKey: paramKey,
                    onOpenSession: (key) => void navigate(sessionPath(key)),
                  }
                : undefined
            }
          />
        </div>
      ) : (
        <div
          className={active ? 'trd-frame' : chatMode ? 'mode-body wsp-frame' : 'mode-body'}
          ref={bodyRef}
          data-collapsed={frame.collapsed || undefined}
        >
          {/* The chat stays the first child in both modes, so it is never remounted. */}
          <ChatView desk={frame.desk} actionsSlot={chatMode ? sessionSlot : undefined} />
          {frame.book}
          {chatMode ? <WorkspaceSide /> : null}
        </div>
      )}
      {frame.sheet}
      {enter === 'trading' ? (
        <div className="trd-poweron" aria-hidden>
          {t('trading.mode.stamp')}
        </div>
      ) : null}
    </div>
  )
}
