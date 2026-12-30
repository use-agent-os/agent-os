import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { expectDeviceSession, storeDeviceSession } from '@/lib/credentials'
import type { Recording } from '@/lib/voice-input'
import { useConnection } from '@/stores/connection'
import { Composer } from './Composer'

// Voice input in the composer: the microphone is off until the gateway has an
// AgentOS Connect key, a take swaps the text field for the waveform, and what
// was said lands after the text already typed.

const voice = vi.hoisted(() => ({
  fetchVoiceAvailable: vi.fn<() => Promise<boolean>>(),
  startRecording: vi.fn<() => Promise<unknown>>(),
  transcribeRecording: vi.fn<(blob: Blob) => Promise<string>>(),
}))

vi.mock('@/lib/voice-input', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/voice-input')>()),
  ...voice,
  // jsdom has no recorder; the app always does.
  canRecord: () => true,
}))
vi.mock('sonner', () => ({ toast: { error: vi.fn(), info: vi.fn(), warning: vi.fn() } }))

function fakeRecording() {
  const take = {
    analyser: { fftSize: 32, getByteTimeDomainData: vi.fn() } as unknown as AnalyserNode,
    startedAt: Date.now(),
    stop: vi.fn(async () => new Blob(['spoken'], { type: 'audio/webm' })),
    cancel: vi.fn(),
  } satisfies Recording
  return take
}

const textbox = () => screen.getByRole('textbox', { hidden: true }) as HTMLTextAreaElement
const mic = () => screen.getByRole('button', { name: 'Voice input' }) as HTMLButtonElement

async function renderWithVoice() {
  const view = render(<Composer onSend={vi.fn()} busy={false} />)
  await waitFor(() => expect(mic().disabled).toBe(false))
  return view
}

/** Start a take and wait until it listens for keys: the waveform shows one step earlier. */
async function startTakeForKeys() {
  const listen = vi.spyOn(window, 'addEventListener')
  fireEvent.click(mic())
  await screen.findByTestId('composer-voice-wave')
  await waitFor(() => expect(listen).toHaveBeenCalledWith('keydown', expect.any(Function)))
  listen.mockRestore()
}

beforeEach(() => {
  useConnection.setState({ state: 'connected' })
  // jsdom has no canvas; the waveform draws nothing without a context.
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  voice.fetchVoiceAvailable.mockReset().mockResolvedValue(true)
  voice.startRecording.mockReset()
  voice.transcribeRecording.mockReset()
})

afterEach(() => {
  storeDeviceSession(null)
  useConnection.setState({ state: 'disconnected' })
})

describe('Composer · voice input', () => {
  it('checks voice when the gateway connects after chat opens, and again on reconnect', async () => {
    useConnection.setState({ state: 'connecting' })
    render(<Composer onSend={vi.fn()} busy={false} />)
    await act(async () => {})
    expect(mic().disabled).toBe(true)
    expect(voice.fetchVoiceAvailable).not.toHaveBeenCalled()

    await act(async () => useConnection.setState({ state: 'connected' }))
    expect(mic().disabled).toBe(false)
    await act(async () => useConnection.setState({ state: 'disconnected' }))
    expect(mic().disabled).toBe(true)

    voice.fetchVoiceAvailable.mockResolvedValue(false)
    await act(async () => useConnection.setState({ state: 'connected' }))
    expect(voice.fetchVoiceAvailable).toHaveBeenCalledTimes(2)
    expect(mic().disabled).toBe(true)
  })

  it('waits for the paired device session before checking voice', async () => {
    expectDeviceSession()
    render(<Composer onSend={vi.fn()} busy={false} />)
    await act(async () => {})
    expect(voice.fetchVoiceAvailable).not.toHaveBeenCalled()

    await act(async () => storeDeviceSession('test-session'))
    expect(voice.fetchVoiceAvailable).toHaveBeenCalledOnce()
    expect(mic().disabled).toBe(false)
  })

  it('ignores a late reply from a previous connection', async () => {
    let reply!: (available: boolean) => void
    voice.fetchVoiceAvailable
      .mockImplementationOnce(() => new Promise((resolve) => (reply = resolve)))
      .mockResolvedValue(false)
    render(<Composer onSend={vi.fn()} busy={false} />)
    await act(async () => {})
    await act(async () => useConnection.setState({ state: 'disconnected' }))
    await act(async () => useConnection.setState({ state: 'connected' }))
    await act(async () => reply(true))
    expect(mic().disabled).toBe(true)
  })

  it('keeps a recording in progress while the gateway reconnects', async () => {
    const take = fakeRecording()
    voice.startRecording.mockResolvedValue(take)
    await renderWithVoice()
    fireEvent.click(mic())
    await screen.findByTestId('composer-voice-wave')

    await act(async () => useConnection.setState({ state: 'disconnected' }))
    await act(async () => useConnection.setState({ state: 'connected' }))
    expect(take.cancel).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Discard recording' }))
    expect(take.cancel).toHaveBeenCalledOnce()
    expect(mic().disabled).toBe(false)
  })

  it('keeps the microphone off when the gateway has no key, and says why', async () => {
    voice.fetchVoiceAvailable.mockResolvedValue(false)
    render(<Composer onSend={vi.fn()} busy={false} />)
    await act(async () => {})

    expect(mic().disabled).toBe(true)
    expect(mic().title).toContain('AGENTOS_API_KEY')
    fireEvent.click(mic())
    expect(voice.startRecording).not.toHaveBeenCalled()
  })

  it('shows the waveform in place of the text field while recording', async () => {
    voice.startRecording.mockResolvedValue(fakeRecording())
    await renderWithVoice()
    expect(screen.queryByTestId('composer-voice-wave')).toBeNull()

    fireEvent.click(mic())

    expect(await screen.findByTestId('composer-voice-wave')).toBeTruthy()
    expect(textbox().hidden).toBe(true)
    expect(screen.getByRole('button', { name: 'Stop and transcribe' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Discard recording' })).toBeTruthy()
  })

  it('puts what was said after the text already typed', async () => {
    const take = fakeRecording()
    voice.startRecording.mockResolvedValue(take)
    voice.transcribeRecording.mockResolvedValue('and ship it')
    const onValueChange = vi.fn()
    render(<Composer onSend={vi.fn()} busy={false} onValueChange={onValueChange} />)
    await waitFor(() => expect(mic().disabled).toBe(false))
    fireEvent.change(textbox(), { target: { value: 'Fix the build ' } })

    fireEvent.click(mic())
    fireEvent.click(await screen.findByRole('button', { name: 'Stop and transcribe' }))

    await waitFor(() => expect(textbox().value).toBe('Fix the build and ship it'))
    expect(take.stop).toHaveBeenCalledOnce()
    expect(voice.transcribeRecording).toHaveBeenCalledOnce()
    expect(onValueChange).toHaveBeenLastCalledWith('Fix the build and ship it')
    expect(textbox().hidden).toBe(false)
    expect(screen.queryByTestId('composer-voice-wave')).toBeNull()
  })

  it('keeps the take on Cmd+Enter, like the check button', async () => {
    const take = fakeRecording()
    voice.startRecording.mockResolvedValue(take)
    voice.transcribeRecording.mockResolvedValue('by keyboard')
    await renderWithVoice()
    await startTakeForKeys()

    // A bare Enter is not the shortcut: nothing to send while recording.
    fireEvent.keyDown(window, { key: 'Enter' })
    expect(take.stop).not.toHaveBeenCalled()

    fireEvent.keyDown(window, { key: 'Enter', metaKey: true })

    await waitFor(() => expect(textbox().value).toBe('by keyboard'))
    expect(take.stop).toHaveBeenCalledOnce()
    expect(take.cancel).not.toHaveBeenCalled()
  })

  it('says so when Speech is switched off for the key', async () => {
    voice.startRecording.mockResolvedValue(fakeRecording())
    const { TranscriptionError } = await import('@/lib/voice-input')
    voice.transcribeRecording.mockRejectedValue(new TranscriptionError('SERVICE_DISABLED'))
    const { toast } = await import('sonner')
    await renderWithVoice()

    fireEvent.click(mic())
    fireEvent.click(await screen.findByRole('button', { name: 'Stop and transcribe' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'Speech is switched off for this API key. Switch it on at connect.useagentos.dev/api-keys.',
      ),
    )
  })

  it('throws the take away on discard and on Escape, sending nothing', async () => {
    const first = fakeRecording()
    const second = fakeRecording()
    voice.startRecording.mockResolvedValueOnce(first).mockResolvedValueOnce(second)
    await renderWithVoice()

    fireEvent.click(mic())
    fireEvent.click(await screen.findByRole('button', { name: 'Discard recording' }))
    expect(first.cancel).toHaveBeenCalledOnce()
    expect(textbox().hidden).toBe(false)

    await startTakeForKeys()
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(second.cancel).toHaveBeenCalledOnce()
    expect(screen.queryByTestId('composer-voice-wave')).toBeNull()
    expect(voice.transcribeRecording).not.toHaveBeenCalled()
  })

  it('closes the microphone when the composer goes away mid-take', async () => {
    const take = fakeRecording()
    voice.startRecording.mockResolvedValue(take)
    const view = await renderWithVoice()
    fireEvent.click(mic())
    await screen.findByTestId('composer-voice-wave')

    view.unmount()

    expect(take.cancel).toHaveBeenCalledOnce()
  })

  it('goes back to the text field when the microphone is refused', async () => {
    voice.startRecording.mockRejectedValue(new DOMException('denied', 'NotAllowedError'))
    const { toast } = await import('sonner')
    await renderWithVoice()

    fireEvent.click(mic())

    await waitFor(() => expect(toast.error).toHaveBeenCalled())
    expect(mic().disabled).toBe(false)
    expect(textbox().hidden).toBe(false)
  })

  it('keeps the typed text when the transcription fails', async () => {
    voice.startRecording.mockResolvedValue(fakeRecording())
    const { TranscriptionError } = await import('@/lib/voice-input')
    voice.transcribeRecording.mockRejectedValue(new TranscriptionError('INSUFFICIENT_BALANCE'))
    const { toast } = await import('sonner')
    await renderWithVoice()
    fireEvent.change(textbox(), { target: { value: 'keep me' } })

    fireEvent.click(mic())
    fireEvent.click(await screen.findByRole('button', { name: 'Stop and transcribe' }))

    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith(
        'Your AgentOS Connect balance is too low for voice input',
      ),
    )
    expect(textbox().value).toBe('keep me')
  })
})
