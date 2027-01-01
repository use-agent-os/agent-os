import { Lock, LockOpen } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webChat'
import { UNLOCK_MODES } from '@/lib/sign-terms'
import { useChatUnlock } from '../chat-unlock'

/**
 * Whether this chat is locked (the agent asks before it changes anything)
 * or unlocked for a while, with the one action that changes it: Unlock
 * (signed with the passkey) or Lock now. Shown only on a paired browser's
 * passkey session, on a gateway that has an unlock; an unlocked chat keeps
 * its Lock now even where the gateway allows no new unlock.
 */
export function UnlockChip({ sessionKey, running }: { sessionKey: string; running: boolean }) {
  const chat = useChatUnlock(sessionKey, running)
  const [announcement, setAnnouncement] = useState('')
  const last = useRef<boolean | null>(null)

  // Said once when the state changes, not on every minute of the countdown.
  useEffect(() => {
    if (!chat.shown) {
      last.current = null
      return
    }
    if (last.current !== null && last.current !== chat.unlocked) {
      setAnnouncement(
        chat.unlocked ? t('webChat.unlockAnnounceOn') : t('webChat.unlockAnnounceOff'),
      )
    }
    last.current = chat.unlocked
  }, [chat.shown, chat.unlocked])

  if (!chat.shown) return null
  return (
    <>
      <UnlockButton
        unlocked={chat.unlocked}
        minutes={chat.minutes}
        mode={chat.mode}
        disabled={chat.busy || (!chat.unlocked && !chat.canUnlock)}
        onClick={() => void (chat.unlocked ? chat.lock() : chat.unlock())}
      />
      <span role="status" aria-live="polite" className="sr-only">
        {announcement}
      </span>
    </>
  )
}

/** The chip itself: where a chat stands, and the one action that changes it. */
export function UnlockButton({
  unlocked,
  minutes,
  mode: gatewayMode,
  disabled,
  onClick,
}: {
  unlocked: boolean
  minutes: number | null
  mode: string
  disabled: boolean
  onClick: () => void
}) {
  const mode = UNLOCK_MODES[gatewayMode] ?? gatewayMode
  const label = !unlocked
    ? t('webChat.unlockStateOff')
    : minutes === null
      ? t('webChat.unlockStateOnUntimed', { mode })
      : t('webChat.unlockStateOn', { minutes, mode })
  return (
    <button
      type="button"
      data-chat-unlock
      data-unlocked={unlocked || undefined}
      disabled={disabled}
      aria-label={`${label} ${unlocked ? t('webChat.unlockLock') : t('webChat.unlockAction')}`}
      title={label}
      onClick={onClick}
      className="btn-soft chat-tool-chip chat-tool-action chat-unlock target"
    >
      {unlocked ? <LockOpen aria-hidden /> : <Lock aria-hidden />}
      <span className="chat-tool-chip-label chat-unlock-state" aria-hidden>
        {!unlocked
          ? t('webChat.unlockOff')
          : minutes === null
            ? t('webChat.unlockOnUntimed')
            : t('webChat.unlockOn', { minutes })}
      </span>
      {unlocked && minutes !== null ? (
        <span className="chat-unlock-short" aria-hidden>
          {t('webChat.unlockShort', { minutes })}
        </span>
      ) : null}
      <span className="chat-unlock-action" aria-hidden>
        {unlocked ? t('webChat.unlockLock') : t('webChat.unlockAction')}
      </span>
    </button>
  )
}
