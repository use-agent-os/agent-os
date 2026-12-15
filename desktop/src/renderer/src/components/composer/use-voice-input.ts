import { useCallback, useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { t, type MessageKey } from '~/i18n'
import {
  fetchVoiceAvailable,
  MAX_RECORDING_MS,
  startRecording,
  transcribeRecording,
  TranscriptionError,
  type Recording,
} from '~/lib/voice-input'

/**
 * `unavailable`: the gateway has no AgentOS Connect key, so the microphone is
 * shown switched off. The rest is one take: asking for the microphone,
 * recording, then waiting for the text.
 */
export type VoiceState = 'unavailable' | 'idle' | 'starting' | 'recording' | 'transcribing'

const ERROR_KEYS: Record<string, MessageKey> = {
  INSUFFICIENT_BALANCE: 'composer.voiceNoBalance',
  INVALID_API_KEY: 'composer.voiceBadKey',
  SERVICE_DISABLED: 'composer.voiceSwitchedOff',
  AUDIO_TOO_LARGE: 'composer.voiceTooLong',
  TOO_LARGE: 'composer.voiceTooLong',
}

export function useVoiceInput(onTranscript: (text: string) => void) {
  const [state, setState] = useState<VoiceState>('unavailable')
  const [recording, setRecording] = useState<Recording | null>(null)
  const recordingRef = useRef<Recording | null>(null)
  const stateRef = useRef<VoiceState>('unavailable')
  const mountedRef = useRef(true)
  const onTranscriptRef = useRef(onTranscript)
  useEffect(() => {
    onTranscriptRef.current = onTranscript
  }, [onTranscript])

  const move = useCallback((next: VoiceState) => {
    stateRef.current = next
    if (mountedRef.current) setState(next)
  }, [])

  useEffect(() => {
    mountedRef.current = true
    const controller = new AbortController()
    void fetchVoiceAvailable(controller.signal).then((available) => {
      if (!controller.signal.aborted && available && stateRef.current === 'unavailable') {
        move('idle')
      }
    })
    return () => {
      mountedRef.current = false
      controller.abort()
      // Leaving the chat mid-take must not leave the microphone open.
      recordingRef.current?.cancel()
      recordingRef.current = null
    }
  }, [move])

  const start = useCallback(async () => {
    if (stateRef.current !== 'idle') return
    move('starting')
    try {
      const take = await startRecording()
      if (!mountedRef.current) return take.cancel()
      recordingRef.current = take
      setRecording(take)
      move('recording')
    } catch (error) {
      const denied =
        error instanceof DOMException &&
        (error.name === 'NotAllowedError' || error.name === 'SecurityError')
      toast.error(t(denied ? 'composer.voiceDenied' : 'composer.voiceNoMic'))
      move('idle')
    }
  }, [move])

  const cancel = useCallback(() => {
    if (stateRef.current !== 'recording') return
    recordingRef.current?.cancel()
    recordingRef.current = null
    setRecording(null)
    move('idle')
  }, [move])

  const stop = useCallback(async () => {
    const take = recordingRef.current
    if (stateRef.current !== 'recording' || !take) return
    recordingRef.current = null
    setRecording(null)
    move('transcribing')
    try {
      const text = await transcribeRecording(await take.stop())
      if (!mountedRef.current) return
      if (text) onTranscriptRef.current(text)
      else toast.info(t('composer.voiceEmpty'))
    } catch (error) {
      const code = error instanceof TranscriptionError ? error.code : 'FAILED'
      toast.error(t(ERROR_KEYS[code] ?? 'composer.voiceFailed'))
    } finally {
      move('idle')
    }
  }, [move])

  // While recording: Escape throws the take away, Cmd/Ctrl+Enter keeps it
  // (the check button), and a long take ends itself.
  useEffect(() => {
    if (state !== 'recording') return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        cancel()
      } else if (event.key === 'Enter' && (event.metaKey || event.ctrlKey) && !event.repeat) {
        event.preventDefault()
        void stop()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    const limit = window.setTimeout(() => void stop(), MAX_RECORDING_MS)
    return () => {
      window.removeEventListener('keydown', onKeyDown)
      window.clearTimeout(limit)
    }
  }, [state, cancel, stop])

  return { state, recording, start, stop, cancel }
}
