import { Check, Loader2, Mic, X } from 'lucide-react'
import { useState, type Dispatch, type RefObject, type SetStateAction } from 'react'
import { toast } from 'sonner'
import { t, type MessageKey } from '@/i18n'
import '@/i18n/en/webChat'
import { useVoiceInput, type VoiceInput, type VoiceNotice } from '@/views/chat/useVoiceInput'
import { useVoiceWave } from '@/views/chat/useVoiceWave'

const NOTICE_KEYS: Record<VoiceNotice, MessageKey> = {
  unsupported: 'webChat.voiceUnsupported',
  denied: 'webChat.voiceDenied',
  noMic: 'webChat.voiceNoMic',
  empty: 'webChat.voiceEmpty',
  noBalance: 'webChat.voiceNoBalance',
  badKey: 'webChat.voiceBadKey',
  switchedOff: 'webChat.voiceSwitchedOff',
  tooLong: 'webChat.voiceTooLong',
  failed: 'webChat.voiceFailed',
}

export function notifyVoice(notice: VoiceNotice) {
  const message = t(NOTICE_KEYS[notice])
  if (notice === 'empty') toast.info(message)
  else toast.error(message)
}

/** What was said goes after whatever is already typed, so a take can continue a sentence. */
export function appendSpoken(current: string, spoken: string): string {
  return current.trim() ? `${current.replace(/\s+$/, '')} ${spoken}` : spoken
}

/**
 * Voice input for a composer's text field. A take's waveform stands in for
 * `field` at the size the field had when the take began, so the composer
 * does not move; the text is added to the draft and the input takes focus.
 */
export function useComposerVoice(
  field: RefObject<HTMLElement | null>,
  input: RefObject<HTMLTextAreaElement | null>,
  setText: Dispatch<SetStateAction<string>>,
) {
  const [height, setHeight] = useState<number>()
  // No memo: the hook keeps the latest callback and never re-subscribes on it.
  const voice = useVoiceInput((spoken: string) => {
    setText((current) => appendSpoken(current, spoken))
    input.current?.focus({ preventScroll: true })
  }, notifyVoice)
  const start = async () => {
    setHeight(field.current?.offsetHeight || undefined)
    await voice.start()
  }
  return {
    voice: { ...voice, start } satisfies VoiceInput,
    /** The take being recorded, or null. */
    take: voice.state === 'recording' ? voice.recording : null,
    height,
  }
}

/** The live waveform that stands in for the text field during a take. */
export function VoiceWave({
  analyser,
  startedAt,
  height,
}: {
  analyser: AnalyserNode
  startedAt: number
  /** The height of the field it replaces, in pixels. */
  height?: number
}) {
  const { canvasRef, elapsed } = useVoiceWave(analyser, startedAt)
  return (
    <div className="chat-voice" data-testid="chat-voice-wave" style={{ height }}>
      <canvas ref={canvasRef} aria-hidden />
      <span className="chat-voice-time" role="timer">
        {elapsed}
      </span>
    </div>
  )
}

/**
 * The toolbar's voice buttons: the microphone, which becomes discard and
 * keep while a take is being recorded, and a spinner while it is transcribed.
 */
export function VoiceControls({ voice }: { voice: VoiceInput }) {
  if (voice.state === 'recording') {
    return (
      <>
        <button
          type="button"
          className="btn-soft chat-tool-icon target"
          aria-label={t('webChat.voiceCancel')}
          title={t('webChat.voiceCancelTitle')}
          onClick={voice.cancel}
        >
          <X aria-hidden />
        </button>
        <button
          type="button"
          className="btn-soft chat-tool-icon target"
          data-voice="keep"
          aria-label={t('webChat.voiceStop')}
          aria-keyshortcuts="Meta+Enter Control+Enter"
          title={t('webChat.voiceStopTitle')}
          onClick={() => void voice.stop()}
        >
          <Check strokeWidth={2.2} aria-hidden />
        </button>
      </>
    )
  }
  if (voice.state === 'transcribing') {
    return (
      <button
        type="button"
        className="btn-soft chat-tool-icon target"
        disabled
        aria-label={t('webChat.voiceTranscribing')}
        title={t('webChat.voiceTranscribing')}
      >
        <Loader2 className="motion-status animate-spin" aria-hidden />
      </button>
    )
  }
  return (
    <button
      type="button"
      className="btn-soft chat-tool-icon target"
      // Off until the gateway has an AgentOS Connect key to transcribe with.
      disabled={voice.state !== 'idle'}
      aria-label={t('webChat.voiceStart')}
      title={t(voice.state === 'unavailable' ? 'webChat.voiceUnavailable' : 'webChat.voiceStart')}
      onClick={() => void voice.start()}
    >
      <Mic aria-hidden />
    </button>
  )
}
