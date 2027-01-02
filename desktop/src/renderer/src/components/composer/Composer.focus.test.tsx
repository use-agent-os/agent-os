import { act, render } from '@testing-library/react'
import { createRef, useEffect, useRef } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { Composer, type ComposerHandle } from './Composer'

let speak: (text: string) => void = () => {}
vi.mock('./use-voice-input', () => ({
  useVoiceInput: (said: (text: string) => void) => {
    speak = said
    return { state: 'idle', supported: false }
  },
}))

// The box takes the focus by itself only when nobody is typing in another place.

function Shell({ chat, handle }: { chat: boolean; handle?: React.Ref<ComposerHandle> }) {
  const field = useRef<HTMLInputElement>(null)
  useEffect(() => field.current?.focus(), [])
  return (
    <>
      <input ref={field} type="password" aria-label="Key" />
      {chat ? <Composer onSend={vi.fn()} busy={false} composerRef={handle} /> : null}
    </>
  )
}
const box = () => document.querySelector('textarea')!
const field = () => document.querySelector('input')!

describe('Composer · the focus', () => {
  it('is left in a field as the box mounts, and taken from nowhere', () => {
    const { rerender } = render(<Shell chat={false} />)
    rerender(<Shell chat />)
    expect(field()).toHaveFocus()
    rerender(<Shell chat={false} />)
    act(() => field().blur())
    rerender(<Shell chat />)
    expect(box()).toHaveFocus()
  })

  it('is left where it is when a draft is put back, and taken when it is asked for', () => {
    const handle = createRef<ComposerHandle>()
    render(<Shell chat handle={handle} />)
    act(() => field().focus())
    act(() => handle.current!.setValue('a draft'))
    expect(box()).toHaveValue('a draft')
    expect(field()).toHaveFocus()
    act(() => handle.current!.focus(false))
    expect(field()).toHaveFocus()
    act(() => handle.current!.focus())
    expect(box()).toHaveFocus()
  })
  it('is left in a field when a spoken text comes late, and taken when nobody types', () => {
    render(<Shell chat />)
    act(() => field().focus())
    act(() => speak('spoken'))
    expect(box()).toHaveValue('spoken')
    expect(field()).toHaveFocus()
    act(() => field().blur())
    act(() => speak('words'))
    expect(box()).toHaveValue('spoken words')
    expect(box()).toHaveFocus()
  })
})
