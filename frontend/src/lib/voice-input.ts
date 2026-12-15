import { apiUrl, gatewayHttpReachable } from '@/lib/api-origin'
import { authenticatedHeaders } from '@/lib/http-auth'

/**
 * Voice input for the composer: record the microphone, show its level while
 * the user speaks, and have the gateway turn the recording into text.
 *
 * The gateway holds the AgentOS Connect key (`AGENTOS_API_KEY`); this side
 * never sees it. It only asks the gateway who would transcribe, and the
 * microphone is offered when the answer is the AgentOS speech service.
 */

const TRANSCRIBE_PATH = '/api/audio/transcribe'
const VOICE_PROVIDER = 'agentos'

/** A recording stops by itself here, so one take stays a small upload. */
export const MAX_RECORDING_MS = 5 * 60_000

/** True when the gateway has an AgentOS Connect key to transcribe with. */
export async function fetchVoiceAvailable(signal?: AbortSignal): Promise<boolean> {
  try {
    if (!gatewayHttpReachable()) return false
    const url = apiUrl(TRANSCRIBE_PATH)
    const response = await fetch(url, {
      headers: authenticatedHeaders(url),
      credentials: 'same-origin',
      signal,
    })
    if (!response.ok) return false
    const body = (await response.json()) as { provider?: unknown }
    return body.provider === VOICE_PROVIDER
  } catch {
    return false
  }
}

/** Why a transcription failed, as the gateway's `code` (or `FAILED`). */
export class TranscriptionError extends Error {
  readonly code: string
  constructor(code: string) {
    super(code)
    this.name = 'TranscriptionError'
    this.code = code
  }
}

const EXTENSIONS: [prefix: string, extension: string][] = [
  ['audio/webm', 'webm'],
  ['audio/mp4', 'm4a'],
  ['audio/ogg', 'ogg'],
  ['audio/wav', 'wav'],
]

export function recordingFilename(mimeType: string): string {
  const match = EXTENSIONS.find(([prefix]) => mimeType.startsWith(prefix))
  return `voice.${match ? match[1] : 'webm'}`
}

export async function transcribeRecording(blob: Blob): Promise<string> {
  const form = new FormData()
  const mime = blob.type || 'audio/webm'
  form.append('file', blob, recordingFilename(mime))
  const url = apiUrl(TRANSCRIBE_PATH)
  let response: Response
  try {
    response = await fetch(url, {
      method: 'POST',
      body: form,
      headers: authenticatedHeaders(url),
      credentials: 'same-origin',
    })
  } catch {
    throw new TranscriptionError('NETWORK')
  }
  const body = (await response.json().catch(() => null)) as {
    text?: unknown
    code?: unknown
  } | null
  if (!response.ok) {
    throw new TranscriptionError(typeof body?.code === 'string' ? body.code : 'FAILED')
  }
  return typeof body?.text === 'string' ? body.text.trim() : ''
}

const MIME_CANDIDATES = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4']

/** The first container this runtime can record, or undefined for its default. */
export function pickMimeType(isSupported: (mime: string) => boolean): string | undefined {
  return MIME_CANDIDATES.find((mime) => isSupported(mime))
}

/**
 * How loud one analyser frame is, 0 to 1. The samples are unsigned bytes
 * around 128 (silence); speech at a normal distance has a small RMS, so it is
 * amplified and eased to make quiet speech visible without clipping loud.
 */
export function frameLevel(samples: Uint8Array): number {
  if (samples.length === 0) return 0
  let sum = 0
  for (const sample of samples) {
    const centred = (sample - 128) / 128
    sum += centred * centred
  }
  const rms = Math.sqrt(sum / samples.length)
  return Math.min(1, Math.sqrt(rms * 4))
}

/** Append a level, keeping the newest `capacity` of them. */
export function pushLevel(levels: number[], level: number, capacity: number): number[] {
  const next =
    levels.length >= capacity ? levels.slice(levels.length - capacity + 1) : levels.slice()
  next.push(level)
  return next
}

/** "0:07", "1:23". */
export function formatElapsed(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000))
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`
}

export interface Recording {
  /** Live microphone signal, for the waveform. */
  readonly analyser: AnalyserNode
  readonly startedAt: number
  /** Ends the take and resolves with what was recorded. */
  stop(): Promise<Blob>
  /** Ends the take and throws the audio away. */
  cancel(): void
}

/**
 * False where recording cannot work at all: a browser hides the microphone
 * API on a page that is not HTTPS or localhost, and some have no recorder.
 */
export function canRecord(): boolean {
  return (
    typeof navigator !== 'undefined' &&
    typeof navigator.mediaDevices?.getUserMedia === 'function' &&
    typeof MediaRecorder !== 'undefined'
  )
}

/** Asks for the microphone and starts recording. Rejects when it is refused. */
export async function startRecording(): Promise<Recording> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true })
  const context = new AudioContext()
  // A context that starts suspended hands the analyser silence, and the
  // waveform would sit flat through the whole take.
  if (context.state === 'suspended') void context.resume().catch(() => {})
  const analyser = context.createAnalyser()
  analyser.fftSize = 1024
  context.createMediaStreamSource(stream).connect(analyser)

  const mimeType = pickMimeType((mime) => MediaRecorder.isTypeSupported(mime))
  const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined)
  const chunks: Blob[] = []
  recorder.addEventListener('dataavailable', (event) => {
    if (event.data.size > 0) chunks.push(event.data)
  })

  let released = false
  const release = () => {
    if (released) return
    released = true
    // Stopping the tracks is what turns the system's microphone indicator off.
    for (const track of stream.getTracks()) track.stop()
    void context.close().catch(() => {})
  }

  recorder.start()
  return {
    analyser,
    startedAt: Date.now(),
    stop: () =>
      new Promise<Blob>((resolve) => {
        const finish = () => {
          release()
          resolve(new Blob(chunks, { type: recorder.mimeType || mimeType || 'audio/webm' }))
        }
        if (recorder.state === 'inactive') return finish()
        recorder.addEventListener('stop', finish, { once: true })
        recorder.stop()
      }),
    cancel: () => {
      if (recorder.state !== 'inactive') recorder.stop()
      release()
    },
  }
}
