import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { Recording } from '@/lib/voice-input'
import { useVoiceInput } from './useVoiceInput'

const voice = vi.hoisted(() => ({
  canRecord: vi.fn(() => true),
  fetchVoiceAvailable: vi.fn(async () => true),
  startRecording: vi.fn(),
  transcribeRecording: vi.fn(),
}))
vi.mock('@/lib/voice-input', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/voice-input')>()),
  ...voice,
}))

function fakeRecording() {
  return {
    analyser: {} as AnalyserNode,
    startedAt: 0,
    stop: vi.fn(async () => new Blob(['spoken'], { type: 'audio/webm' })),
    cancel: vi.fn(),
  } satisfies Recording
}

async function recording() {
  const take = fakeRecording()
  voice.startRecording.mockResolvedValue(take)
  const onTranscript = vi.fn()
  const onNotice = vi.fn()
  const hook = renderHook(() => useVoiceInput(onTranscript, onNotice))
  await waitFor(() => expect(hook.result.current.state).toBe('idle'))
  await act(() => hook.result.current.start())
  expect(hook.result.current.state).toBe('recording')
  return { take, onTranscript, onNotice, ...hook }
}

beforeEach(() => {
  voice.canRecord.mockReturnValue(true)
  voice.fetchVoiceAvailable.mockResolvedValue(true)
})
afterEach(() => {
  vi.clearAllMocks()
})

describe('useVoiceInput', () => {
  it('stays unavailable when the gateway has no key to transcribe with', async () => {
    voice.fetchVoiceAvailable.mockResolvedValue(false)
    const { result } = renderHook(() => useVoiceInput(vi.fn(), vi.fn()))
    await act(async () => {})
    expect(result.current.state).toBe('unavailable')
    await act(() => result.current.start())
    expect(voice.startRecording).not.toHaveBeenCalled()
  })

  it('hands over the text of a kept take', async () => {
    const { result, take, onTranscript, onNotice } = await recording()
    voice.transcribeRecording.mockResolvedValue('hello there')

    await act(() => result.current.stop())

    expect(take.stop).toHaveBeenCalledOnce()
    expect(onTranscript).toHaveBeenCalledWith('hello there')
    expect(onNotice).not.toHaveBeenCalled()
    expect(result.current.state).toBe('idle')
  })

  it('keeps the take on Cmd+Enter or Ctrl+Enter, and not on a bare Enter', async () => {
    const { result, take, onTranscript } = await recording()
    voice.transcribeRecording.mockResolvedValue('by keyboard')

    act(() => void window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' })))
    expect(take.stop).not.toHaveBeenCalled()

    act(
      () =>
        void window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true })),
    )
    await waitFor(() => expect(onTranscript).toHaveBeenCalledWith('by keyboard'))
    expect(result.current.state).toBe('idle')
  })

  it('throws the take away on Escape, sending nothing', async () => {
    const { result, take } = await recording()

    act(() => void window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' })))

    expect(take.cancel).toHaveBeenCalledOnce()
    expect(voice.transcribeRecording).not.toHaveBeenCalled()
    expect(result.current.state).toBe('idle')
  })

  it('closes the microphone when the composer goes away mid-take', async () => {
    const { take, unmount } = await recording()
    unmount()
    expect(take.cancel).toHaveBeenCalledOnce()
  })

  it.each([
    ['INSUFFICIENT_BALANCE', 'noBalance'],
    ['INVALID_API_KEY', 'badKey'],
    ['SERVICE_DISABLED', 'switchedOff'],
    ['AUDIO_TOO_LARGE', 'tooLong'],
    ['PROVIDER_ERROR', 'failed'],
  ])('reports the gateway code %s as %s', async (code, notice) => {
    const { TranscriptionError } = await import('@/lib/voice-input')
    const { result, onNotice, onTranscript } = await recording()
    voice.transcribeRecording.mockRejectedValue(new TranscriptionError(code))

    await act(() => result.current.stop())

    expect(onNotice).toHaveBeenCalledWith(notice)
    expect(onTranscript).not.toHaveBeenCalled()
    expect(result.current.state).toBe('idle')
  })

  it('says a silent take was empty', async () => {
    const { result, onNotice } = await recording()
    voice.transcribeRecording.mockResolvedValue('')
    await act(() => result.current.stop())
    expect(onNotice).toHaveBeenCalledWith('empty')
  })

  it('tells a refused microphone from one that would not start', async () => {
    const onNotice = vi.fn()
    const { result } = renderHook(() => useVoiceInput(vi.fn(), onNotice))
    await waitFor(() => expect(result.current.state).toBe('idle'))

    voice.startRecording.mockRejectedValueOnce(new DOMException('no', 'NotAllowedError'))
    await act(() => result.current.start())
    expect(onNotice).toHaveBeenLastCalledWith('denied')

    voice.startRecording.mockRejectedValueOnce(new Error('no device'))
    await act(() => result.current.start())
    expect(onNotice).toHaveBeenLastCalledWith('noMic')
    expect(result.current.state).toBe('idle')
  })

  it('says so where the page cannot record at all, without asking for the microphone', async () => {
    // A browser hides the microphone API on plain HTTP off localhost.
    voice.canRecord.mockReturnValue(false)
    const onNotice = vi.fn()
    const { result } = renderHook(() => useVoiceInput(vi.fn(), onNotice))
    await waitFor(() => expect(result.current.state).toBe('idle'))

    await act(() => result.current.start())

    expect(onNotice).toHaveBeenCalledWith('unsupported')
    expect(voice.startRecording).not.toHaveBeenCalled()
    expect(result.current.state).toBe('idle')
  })
})
