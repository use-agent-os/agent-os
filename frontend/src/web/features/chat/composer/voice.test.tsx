import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { toast } from 'sonner'
import { afterEach, describe, expect, it, vi } from 'vitest'
import type { VoiceInput, VoiceState } from '@/views/chat/useVoiceInput'
import { appendSpoken, notifyVoice, useComposerVoice, VoiceControls } from './voice'

vi.mock('sonner', () => ({ toast: { error: vi.fn(), info: vi.fn() } }))
vi.mock('@/lib/voice-input', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/voice-input')>()),
  canRecord: () => true,
  fetchVoiceAvailable: async () => true,
  startRecording: async () => ({
    analyser: {} as AnalyserNode,
    startedAt: 0,
    stop: async () => new Blob(['spoken'], { type: 'audio/webm' }),
    cancel: () => {},
  }),
  transcribeRecording: async () => 'the last run',
}))

function fakeVoice(state: VoiceState): VoiceInput {
  return {
    state,
    recording: null,
    start: vi.fn(async () => {}),
    stop: vi.fn(async () => {}),
    cancel: vi.fn(),
  }
}

afterEach(() => {
  vi.clearAllMocks()
})

describe('web composer · voice controls', () => {
  it('shows the microphone switched off, and says how to turn it on, without a key', () => {
    const voice = fakeVoice('unavailable')
    render(<VoiceControls voice={voice} />)
    const mic = screen.getByRole('button', { name: 'Voice input' })
    expect(mic).toBeDisabled()
    expect(mic).toHaveAttribute('title', 'Voice input: set AGENTOS_API_KEY to turn it on')
  })

  it('starts a take from the microphone', () => {
    const voice = fakeVoice('idle')
    render(<VoiceControls voice={voice} />)
    fireEvent.click(screen.getByRole('button', { name: 'Voice input' }))
    expect(voice.start).toHaveBeenCalledOnce()
  })

  it('offers discard and keep while recording, in place of the microphone', () => {
    const voice = fakeVoice('recording')
    render(<VoiceControls voice={voice} />)
    expect(screen.queryByRole('button', { name: 'Voice input' })).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Discard recording' }))
    expect(voice.cancel).toHaveBeenCalledOnce()
    expect(voice.stop).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Stop and transcribe' }))
    expect(voice.stop).toHaveBeenCalledOnce()
  })

  it('cannot be pressed again while the take is being transcribed', () => {
    render(<VoiceControls voice={fakeVoice('transcribing')} />)
    expect(screen.getByRole('button', { name: 'Transcribing…' })).toBeDisabled()
  })
})

describe('web composer · voice text and notices', () => {
  it('adds what was said after what is already typed', () => {
    expect(appendSpoken('', 'hello')).toBe('hello')
    expect(appendSpoken('   ', 'hello')).toBe('hello')
    expect(appendSpoken('Summarise this:  \n', 'the last run')).toBe('Summarise this: the last run')
  })

  it('names the cause when Speech is switched off for the key', () => {
    notifyVoice('switchedOff')
    expect(toast.error).toHaveBeenCalledWith(
      'Speech is switched off for this API key. Switch it on at connect.useagentos.dev/api-keys.',
    )
  })

  it('treats a silent take as information, not an error', () => {
    notifyVoice('empty')
    expect(toast.info).toHaveBeenCalledWith('No speech was heard')
    expect(toast.error).not.toHaveBeenCalled()
  })
})

describe('web composer · a take in the field', () => {
  it('keeps the size of the field it replaces, then adds the text and takes focus back', async () => {
    const field = document.createElement('div')
    Object.defineProperty(field, 'offsetHeight', { value: 132 })
    const input = document.createElement('textarea')
    document.body.append(input)
    let text = 'Summarise this: '
    const setText = vi.fn((next: string | ((current: string) => string)) => {
      text = typeof next === 'function' ? next(text) : next
    })
    const { result } = renderHook(() =>
      useComposerVoice({ current: field }, { current: input }, setText),
    )
    await waitFor(() => expect(result.current.voice.state).toBe('idle'))

    await act(() => result.current.voice.start())
    expect(result.current.take).not.toBeNull()
    expect(result.current.height).toBe(132)

    await act(() => result.current.voice.stop())
    expect(result.current.take).toBeNull()
    expect(text).toBe('Summarise this: the last run')
    expect(document.activeElement).toBe(input)
    input.remove()
  })
})
