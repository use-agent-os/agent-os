import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  canRecord,
  fetchVoiceAvailable,
  formatElapsed,
  frameLevel,
  pickMimeType,
  pushLevel,
  recordingFilename,
  transcribeRecording,
  TranscriptionError,
} from './voice-input'

vi.mock('@/lib/api-origin', () => ({
  apiUrl: (path: string) => `http://gateway.test${path}`,
  gatewayHttpReachable: () => true,
}))
vi.mock('@/lib/http-auth', () => ({
  authenticatedHeaders: () => ({ Authorization: 'Bearer session' }),
}))

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('voice input · availability', () => {
  it('is on only when the gateway transcribes with the AgentOS speech service', async () => {
    const fetchMock = vi.fn(async () => json({ available: true, provider: 'agentos' }))
    vi.stubGlobal('fetch', fetchMock)
    expect(await fetchVoiceAvailable()).toBe(true)
    expect(fetchMock).toHaveBeenCalledWith(
      'http://gateway.test/api/audio/transcribe',
      expect.objectContaining({ headers: { Authorization: 'Bearer session' } }),
    )
  })

  it('is off for another provider, no provider, an error or an unreachable gateway', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => json({ available: true, provider: 'elevenlabs' })),
    )
    expect(await fetchVoiceAvailable()).toBe(false)
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => json({ available: false, provider: null })),
    )
    expect(await fetchVoiceAvailable()).toBe(false)
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => json({ error: 'nope' }, 401)),
    )
    expect(await fetchVoiceAvailable()).toBe(false)
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('offline')
      }),
    )
    expect(await fetchVoiceAvailable()).toBe(false)
  })
})

describe('voice input · transcription', () => {
  it('uploads the recording as a file and returns the trimmed text', async () => {
    const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async () =>
      json({ text: '  hello there \n', provider: 'agentos' }),
    )
    vi.stubGlobal('fetch', fetchMock)
    const blob = new Blob(['spoken'], { type: 'audio/webm;codecs=opus' })

    expect(await transcribeRecording(blob)).toBe('hello there')

    const [url, init] = fetchMock.mock.calls[0]!
    expect(url).toBe('http://gateway.test/api/audio/transcribe')
    expect(init?.method).toBe('POST')
    const file = (init?.body as FormData).get('file') as File
    expect(file.name).toBe('voice.webm')
    expect(file.size).toBe(6)
  })

  it("reports the gateway's code when the request is refused", async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => json({ error: 'low', code: 'INSUFFICIENT_BALANCE' }, 402)),
    )
    await expect(transcribeRecording(new Blob(['x']))).rejects.toMatchObject({
      name: 'TranscriptionError',
      code: 'INSUFFICIENT_BALANCE',
    })
  })

  it('reports FAILED without a code and NETWORK when the gateway is gone', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('<html>', { status: 500 })),
    )
    await expect(transcribeRecording(new Blob(['x']))).rejects.toEqual(
      new TranscriptionError('FAILED'),
    )
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => {
        throw new TypeError('offline')
      }),
    )
    await expect(transcribeRecording(new Blob(['x']))).rejects.toEqual(
      new TranscriptionError('NETWORK'),
    )
  })
})

describe('voice input · helpers', () => {
  it('names the upload after its container', () => {
    expect(recordingFilename('audio/webm;codecs=opus')).toBe('voice.webm')
    expect(recordingFilename('audio/mp4')).toBe('voice.m4a')
    expect(recordingFilename('')).toBe('voice.webm')
  })

  it('picks the first container the runtime can record', () => {
    expect(pickMimeType(() => true)).toBe('audio/webm;codecs=opus')
    expect(pickMimeType((mime) => mime === 'audio/mp4')).toBe('audio/mp4')
    expect(pickMimeType(() => false)).toBeUndefined()
  })

  it('reads silence as zero and louder frames as higher, never past one', () => {
    const silence = new Uint8Array(256).fill(128)
    const quiet = Uint8Array.from({ length: 256 }, (_, i) => (i % 2 ? 132 : 124))
    const loud = Uint8Array.from({ length: 256 }, (_, i) => (i % 2 ? 255 : 0))
    expect(frameLevel(silence)).toBe(0)
    expect(frameLevel(quiet)).toBeGreaterThan(0.2)
    expect(frameLevel(loud)).toBe(1)
    expect(frameLevel(quiet)).toBeLessThan(frameLevel(loud))
    expect(frameLevel(new Uint8Array(0))).toBe(0)
  })

  it('keeps only the newest levels', () => {
    expect(pushLevel([], 0.5, 3)).toEqual([0.5])
    expect(pushLevel([0.1, 0.2, 0.3], 0.4, 3)).toEqual([0.2, 0.3, 0.4])
  })

  it('formats the elapsed time as minutes and seconds', () => {
    expect(formatElapsed(0)).toBe('0:00')
    expect(formatElapsed(7_900)).toBe('0:07')
    expect(formatElapsed(83_000)).toBe('1:23')
  })
})

describe('voice input · can this page record', () => {
  it('is false where the browser hides the microphone API or has no recorder', () => {
    // jsdom has neither, like a browser on plain HTTP off localhost.
    expect(canRecord()).toBe(false)

    vi.stubGlobal('navigator', { mediaDevices: { getUserMedia: () => {} } })
    expect(canRecord()).toBe(false)

    vi.stubGlobal('MediaRecorder', class {})
    expect(canRecord()).toBe(true)
  })
})
