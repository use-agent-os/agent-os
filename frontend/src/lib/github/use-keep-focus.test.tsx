import { act, cleanup, render, screen } from '@testing-library/react'
import { useEffect, useState } from 'react'
import { createPortal, flushSync } from 'react-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useKeepFocus } from './use-keep-focus'

type Place = 'first' | 'second' | 'none'
let place: (at: Place) => void
let dialog: (open: boolean) => void
let settle: (settled: boolean) => void

function Page() {
  const [at, setAt] = useState<Place>('first')
  const [settled, setSettled] = useState(true)
  const { root, onFocus, onBlur } = useKeepFocus({ settled, row: '.row', lists: '#lists' })
  useEffect(() => {
    place = setAt
    settle = setSettled
  }, [])
  const row = (
    <li className="row">
      <button data-ticket="t7">Ticket</button>
      <a href="#x">Link</a>
    </li>
  )
  return (
    <div ref={root} onFocus={onFocus} onBlur={onBlur}>
      <ul>{at === 'first' ? row : null}</ul>
      <h2 id="lists" tabIndex={-1}>
        Tickets
      </h2>
      <ul>{at === 'second' ? row : null}</ul>
    </div>
  )
}

/** Beside the page, as the palette is: its focus events do not reach the page. */
function Beside() {
  const [open, setOpen] = useState(false)
  useEffect(() => {
    dialog = setOpen
  }, [])
  return (
    <>
      <button>Outside</button>
      {open
        ? createPortal(
            <div role="dialog">
              <input aria-label="Search" />
            </div>,
            document.body,
          )
        : null}
    </>
  )
}

const ticket = () => screen.getByRole('button', { name: 'Ticket' })
const turn = () => act(async () => void (await vi.advanceTimersByTimeAsync(1)))

beforeEach(() => {
  vi.useFakeTimers()
  render(
    <>
      <Page />
      <Beside />
    </>,
  )
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('the keyboard falls on nothing', () => {
  it('because its row was removed: it goes on at the row in its new place', async () => {
    act(() => ticket().focus())
    act(() => {
      ticket().blur()
      flushSync(() => {
        place('none')
        settle(false)
      })
    })
    await turn()
    expect(document.body).toHaveFocus()
    act(() => place('second'))
    expect(ticket()).toHaveFocus()
  })

  it('because of a click there: it is left alone when the row moves later', async () => {
    act(() => ticket().focus())
    act(() => ticket().blur())
    await turn()
    act(() => place('second'))
    await turn()
    expect(document.body).toHaveFocus()
  })
})

describe('a dialog is open over the page', () => {
  async function openFrom(el: HTMLElement) {
    act(() => el.focus())
    act(() => dialog(true))
    act(() => screen.getByLabelText('Search').focus())
    await turn()
  }
  const close = async () => {
    act(() => dialog(false))
    await turn()
  }

  it('gives the keyboard back to a row that moved meanwhile', async () => {
    await openFrom(screen.getByRole('link'))
    act(() => place('second'))
    expect(screen.getByLabelText('Search')).toHaveFocus()
    await close()
    expect(ticket()).toHaveFocus()
  })

  it('gives it to the heading when the row is in no list, once the lists settled', async () => {
    await openFrom(ticket())
    act(() => {
      place('none')
      settle(false)
    })
    await close()
    expect(document.body).toHaveFocus()
    act(() => settle(true))
    expect(screen.getByRole('heading')).toHaveFocus()
  })

  it('does not take it when the row never moved and the dialog gave it to nothing', async () => {
    await openFrom(ticket())
    act(() => screen.getByLabelText('Search').blur())
    await close()
    expect(document.body).toHaveFocus()
  })

  it('does not take it back from somewhere else on the screen', async () => {
    await openFrom(ticket())
    act(() => place('second'))
    act(() => screen.getByRole('button', { name: 'Outside' }).focus())
    act(() => screen.getByRole('button', { name: 'Outside' }).blur())
    await close()
    act(() => place('first'))
    await turn()
    expect(document.body).toHaveFocus()
  })
})
