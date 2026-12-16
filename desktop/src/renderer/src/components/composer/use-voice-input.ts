import { toast } from 'sonner'
import {
  useVoiceInput as useSharedVoiceInput,
  type VoiceInput,
  type VoiceNotice,
} from '@/views/chat/useVoiceInput'
import { t, type MessageKey } from '~/i18n'

const NOTICE_KEYS: Record<VoiceNotice, MessageKey> = {
  // The app always has the recorder; a missing one is a microphone problem.
  unsupported: 'composer.voiceNoMic',
  denied: 'composer.voiceDenied',
  noMic: 'composer.voiceNoMic',
  empty: 'composer.voiceEmpty',
  noBalance: 'composer.voiceNoBalance',
  badKey: 'composer.voiceBadKey',
  switchedOff: 'composer.voiceSwitchedOff',
  tooLong: 'composer.voiceTooLong',
  failed: 'composer.voiceFailed',
}

function notify(notice: VoiceNotice) {
  const message = t(NOTICE_KEYS[notice])
  if (notice === 'empty') toast.info(message)
  else toast.error(message)
}

/** The composer's voice input, with the desktop app's own wording. */
export function useVoiceInput(onTranscript: (text: string) => void): VoiceInput {
  return useSharedVoiceInput(onTranscript, notify)
}
