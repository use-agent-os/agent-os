import { useCallback, useEffect, useRef, useState } from 'react'
import { deviceSessionReady } from '@/lib/credentials'
import {
  canRecord,
  fetchVoiceAvailable,
  MAX_RECORDING_MS,
  startRecording,
  transcribeRecording,
  TranscriptionError,
  type Recording,
} from '@/lib/voice-input'

/**
 * `unavailable`: the gateway has no AgentOS Connect key, so the microphone is
 * shown switched off. The rest is one take: asking for the microphone,
 * recording, then waiting for the text.
 */
export type VoiceState = 'unavailable' | 'idle' | 'starting' | 'recording' | 'transcribing'

/**
 * Something the user should be told. Each UI words these itself: the desktop
 * app and the web console point at different places to fix them.
 */
export type VoiceNotice =
  | 'unsupported'
  | 'denied'
  | 'noMic'
  | 'empty'
  | 'noBalance'
  | 'badKey'
  | 'switchedOff'
  | 'tooLong'
  | 'failed'

/** The gateway's error codes, as notices. Anything else is `failed`. */
const CODE_NOTICES: Record<string, VoiceNotice> = {
  INSUFFICIENT_BALANCE: 'noBalance',
  INVALID_API_KEY: 'badKey',
  SERVICE_DISABLED: 'switchedOff',
  AUDIO_TOO_LARGE: 'tooLong',
  TOO_LARGE: 'tooLong',
}

export interface VoiceInput {
  state: VoiceState
  /** The take in progress, while `state` is `recording`. */
  recording: Recording | null
  start(): Promise<void>
  /** Ends the take and transcribes it. */
  stop(): Promise<void>
  /** Ends the take and throws it away. */
  cancel(): void
}

export function useVoiceInput(
  onTranscript: (text: string) => void,
  onNotice: (notice: VoiceNotice) => void,
  gatewayReady = true,
): VoiceInput {
  const [available, setAvailable] = useState(false)
  const [state, setState] = useState<VoiceState>('idle')
  const [recording, setRecording] = useState<Recording | null>(null)
  const recordingRef = useRef<Recording | null>(null)
  const stateRef = useRef<VoiceState>('idle')
  const mountedRef = useRef(true)
  const onTranscriptRef = useRef(onTranscript)
  const onNoticeRef = useRef(onNotice)
  useEffect(() => {
    onTranscriptRef.current = onTranscript
    onNoticeRef.current = onNotice
  }, [onTranscript, onNotice])

  const move = useCallback((next: VoiceState) => {
    stateRef.current = next
    if (mountedRef.current) setState(next)
  }, [])

  // A paired gateway can open the socket before its HTTP session arrives.
  // Recheck on reconnect without tearing down a recording in progress.
  useEffect(() => {
    if (!gatewayReady) return
    const controller = new AbortController()
    const { signal } = controller
    void deviceSessionReady().then(async () => {
      if (signal.aborted) return
      const enabled = await fetchVoiceAvailable(signal)
      if (!signal.aborted) setAvailable(enabled)
    })
    return () => {
      controller.abort()
      setAvailable(false)
    }
  }, [gatewayReady])

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
      // Leaving the chat mid-take must not leave the microphone open.
      recordingRef.current?.cancel()
      recordingRef.current = null
    }
  }, [])

  const start = useCallback(async () => {
    if (!available || stateRef.current !== 'idle') return
    if (!canRecord()) return onNoticeRef.current('unsupported')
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
      onNoticeRef.current(denied ? 'denied' : 'noMic')
      move('idle')
    }
  }, [available, move])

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
      else onNoticeRef.current('empty')
    } catch (error) {
      const code = error instanceof TranscriptionError ? error.code : 'FAILED'
      onNoticeRef.current(CODE_NOTICES[code] ?? 'failed')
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

  return {
    state: state === 'idle' && !available ? 'unavailable' : state,
    recording,
    start,
    stop,
    cancel,
  }
}
