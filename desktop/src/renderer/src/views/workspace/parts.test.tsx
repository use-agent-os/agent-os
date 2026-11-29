import { act, fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { CodeXml, Eye, Maximize2, Package, Scissors, TriangleAlert } from 'lucide-react'
import { useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import {
  Banner,
  COPY_DONE_MS,
  CommandChip,
  IconButton,
  LinkButton,
  Note,
  Seg,
  StateScreen,
  Wait,
  WAIT_DELAY_MS,
} from './parts'

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
vi.mock('sonner', () => ({ toast }))

afterEach(() => {
  vi.useRealTimers()
  toast.success.mockReset()
  toast.error.mockReset()
})

describe('StateScreen', () => {
  it('is a plain screen when nothing is wrong, with the tile hidden from the tree', () => {
    const { container } = render(
      <StateScreen icon={Package} title="Nothing here yet" body="Files show up here." />,
    )
    const root = container.querySelector('.wsp-state')
    expect(root).not.toHaveAttribute('role')
    expect(root).not.toHaveAttribute('data-tone')
    expect(container.querySelector('.wsp-state__tile')).toHaveAttribute('aria-hidden', 'true')
    expect(screen.getByText('Nothing here yet')).toHaveClass('wsp-state__title')
    expect(screen.getByText('Files show up here.')).toHaveClass('wsp-state__body')
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('is an alert when a request failed, and shows the detail, actions and error in order', () => {
    const retry = vi.fn()
    const { container } = render(
      <StateScreen
        icon={TriangleAlert}
        tone="danger"
        title="Could not load"
        body="The gateway did not answer this request."
        detail="ECONNRESET"
        actions={<button onClick={retry}>Try again</button>}
        error="Could not start the browser: boom"
      />,
    )
    const root = container.querySelector('.wsp-state')
    expect(root).toHaveAttribute('role', 'alert')
    expect(root).toHaveAttribute('data-tone', 'danger')
    expect(screen.getByText('ECONNRESET')).toHaveClass('wsp-state__detail')
    const error = screen.getByText('Could not start the browser: boom')
    expect(error).toHaveClass('wsp-state__error')
    expect(error).toHaveAttribute('role', 'alert')
    const order = [...root!.children].map((el) => el.className)
    expect(order).toEqual([
      'wsp-state__tile',
      'wsp-state__title',
      'wsp-state__body',
      'wsp-state__detail',
      'wsp-state__actions',
      'wsp-state__error',
    ])
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(retry).toHaveBeenCalledOnce()
  })

  it('is not an alert when it waits on the user, and carries the command chip', () => {
    const { container } = render(
      <StateScreen
        icon={Package}
        tone="warn"
        title="The browser engine is not installed"
        command="agent-browser install"
      />,
    )
    expect(container.querySelector('.wsp-state')).toHaveAttribute('data-tone', 'warn')
    expect(screen.queryByRole('alert')).toBeNull()
    expect(container.querySelector('.wsp-cmd__text')).toHaveTextContent('agent-browser install')
  })
})

describe('Wait', () => {
  beforeEach(() => vi.useFakeTimers())

  it('says nothing for the first 150 ms, then shows a status', () => {
    render(<Wait label="Loading" />)
    expect(WAIT_DELAY_MS).toBe(150)
    act(() => vi.advanceTimersByTime(WAIT_DELAY_MS - 1))
    expect(screen.queryByRole('status')).toBeNull()
    expect(screen.queryByText('Loading')).toBeNull()
    act(() => vi.advanceTimersByTime(1))
    const status = screen.getByRole('status')
    expect(status).toHaveClass('wsp-wait')
    expect(status).toHaveTextContent('Loading')
  })

  it('never shows when the wait ends first', () => {
    const { unmount } = render(<Wait label="Loading" />)
    act(() => vi.advanceTimersByTime(100))
    unmount()
    act(() => vi.advanceTimersByTime(1000))
    expect(screen.queryByRole('status')).toBeNull()
  })
})

describe('Banner and Note', () => {
  it('is an alert with its tone, both sentences, an action and a dismiss', () => {
    const retry = vi.fn()
    const dismiss = vi.fn()
    render(
      <Banner
        tone="warn"
        text="Could not refresh the page."
        rest="Showing the picture from 14:31:50."
        action={{ label: 'Try again', onClick: retry }}
        onDismiss={dismiss}
      />,
    )
    const banner = screen.getByRole('alert')
    expect(banner).toHaveClass('wsp-banner')
    expect(banner).toHaveAttribute('data-tone', 'warn')
    expect(banner.querySelector('.wsp-banner__text')).toHaveTextContent(
      'Could not refresh the page. Showing the picture from 14:31:50.',
    )
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(retry).toHaveBeenCalledOnce()
    const close = screen.getByRole('button', { name: 'Dismiss' })
    expect(close).toHaveAttribute('title', 'Dismiss')
    fireEvent.click(close)
    expect(dismiss).toHaveBeenCalledOnce()
  })

  it('has no dismiss button unless asked for one', () => {
    render(<Banner tone="danger" text="The browser is no longer running." />)
    expect(screen.getByRole('alert')).toHaveAttribute('data-tone', 'danger')
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('draws a note as a note, never an alert', () => {
    render(<Note icon={Scissors} text="Showing the first 1 MB of 3.1 MB." />)
    expect(screen.getByRole('note')).toHaveClass('wsp-note')
    expect(screen.getByRole('note')).toHaveTextContent('Showing the first 1 MB of 3.1 MB.')
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

describe('CommandChip', () => {
  const command = 'npm install -g agent-browser && agent-browser install'
  let writeText: ReturnType<typeof vi.fn<(text: string) => Promise<void>>>

  beforeEach(() => {
    writeText = vi.fn<(text: string) => Promise<void>>(() => Promise.resolve())
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
  })

  it('copies exactly the command, says so, and shows done for 1.2 s', async () => {
    vi.useFakeTimers()
    render(<CommandChip command={command} />)
    const copy = screen.getByRole('button', { name: 'Copy command' })
    expect(copy).toHaveAttribute('title', 'Copy command')
    expect(copy).not.toHaveAttribute('data-done')

    await act(async () => {
      fireEvent.click(copy)
    })
    expect(writeText).toHaveBeenCalledExactlyOnceWith(command)
    expect(toast.success).toHaveBeenCalledWith('Command copied')
    expect(copy).toHaveAttribute('data-done', 'true')

    expect(COPY_DONE_MS).toBe(1200)
    act(() => vi.advanceTimersByTime(COPY_DONE_MS - 1))
    expect(copy).toHaveAttribute('data-done', 'true')
    act(() => vi.advanceTimersByTime(1))
    expect(copy).not.toHaveAttribute('data-done')
  })

  it('shows the command with no prompt in its text, and takes its own labels', async () => {
    const { container } = render(
      <CommandChip command="ls" copyLabel="Copy it" copiedMessage="It is copied" />,
    )
    expect(container.querySelector('.wsp-cmd__text')?.textContent).toBe('ls')
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Copy it' }))
    })
    expect(toast.success).toHaveBeenCalledWith('It is copied')
  })

  it('reports a failed copy and does not claim it is done', async () => {
    writeText.mockImplementation(() => Promise.reject(new Error('denied')))
    render(<CommandChip command={command} />)
    const copy = screen.getByRole('button', { name: 'Copy command' })
    await act(async () => {
      fireEvent.click(copy)
    })
    expect(toast.error).toHaveBeenCalledWith('Could not copy')
    expect(toast.success).not.toHaveBeenCalled()
    expect(copy).not.toHaveAttribute('data-done')
  })
})

describe('Seg', () => {
  type View = 'rendered' | 'source'
  const options = [
    { value: 'rendered', label: 'Preview', icon: Eye },
    { value: 'source', label: 'Source', icon: CodeXml },
  ] as const

  function Harness({ onChange }: { onChange?: (v: View) => void }) {
    const [value, setValue] = useState<View>('rendered')
    return (
      <Seg<View>
        label="View"
        options={options}
        value={value}
        labels="auto"
        onChange={(v) => {
          onChange?.(v)
          setValue(v)
        }}
      />
    )
  }

  it('is a named radiogroup with one tab stop on the selected radio', () => {
    render(<Harness />)
    const group = screen.getByRole('radiogroup', { name: 'View' })
    expect(group).toHaveClass('wsp-seg')
    expect(group).toHaveAttribute('data-labels', 'auto')
    expect(group).not.toHaveAttribute('data-size')
    const preview = screen.getByRole('radio', { name: 'Preview' })
    const source = screen.getByRole('radio', { name: 'Source' })
    expect(preview).toHaveAttribute('aria-checked', 'true')
    expect(source).toHaveAttribute('aria-checked', 'false')
    expect(preview).toHaveAttribute('tabindex', '0')
    expect(source).toHaveAttribute('tabindex', '-1')
    expect(source).toHaveAttribute('title', 'Source')
  })

  it('moves and selects with the arrow keys, wraps, and goes to the ends', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<Harness onChange={onChange} />)
    const preview = screen.getByRole('radio', { name: 'Preview' })
    const source = screen.getByRole('radio', { name: 'Source' })

    await user.tab()
    expect(preview).toHaveFocus()
    await user.keyboard('{ArrowRight}')
    expect(onChange).toHaveBeenLastCalledWith('source')
    expect(source).toHaveFocus()
    expect(source).toHaveAttribute('aria-checked', 'true')
    expect(source).toHaveAttribute('tabindex', '0')
    expect(preview).toHaveAttribute('tabindex', '-1')

    await user.keyboard('{ArrowRight}')
    expect(onChange).toHaveBeenLastCalledWith('rendered')
    expect(preview).toHaveFocus()

    await user.keyboard('{ArrowLeft}')
    expect(onChange).toHaveBeenLastCalledWith('source')
    expect(source).toHaveFocus()

    await user.keyboard('{Home}')
    expect(preview).toHaveFocus()
    expect(preview).toHaveAttribute('aria-checked', 'true')
    await user.keyboard('{End}')
    expect(source).toHaveFocus()
    expect(onChange).toHaveBeenCalledTimes(5)
  })

  it('selects on click, and a click on the selected one reports nothing', async () => {
    const user = userEvent.setup()
    const onChange = vi.fn()
    render(<Harness onChange={onChange} />)
    await user.click(screen.getByRole('radio', { name: 'Preview' }))
    expect(onChange).not.toHaveBeenCalled()
    await user.click(screen.getByRole('radio', { name: 'Source' }))
    expect(onChange).toHaveBeenCalledExactlyOnceWith('source')
  })

  it('marks the small size', () => {
    render(
      <Seg
        label="Page size"
        size="sm"
        options={[
          { value: 'fit', label: 'Fit' },
          { value: 'actual', label: '100%' },
        ]}
        value="fit"
        onChange={() => {}}
      />,
    )
    const group = screen.getByRole('radiogroup', { name: 'Page size' })
    expect(group).toHaveAttribute('data-size', 'sm')
    expect(group).not.toHaveAttribute('data-labels')
  })
})

describe('IconButton', () => {
  it('is the ghost icon button, named by its label', () => {
    const onClick = vi.fn()
    render(<IconButton icon={Maximize2} label="Expand over the window" onClick={onClick} />)
    const button = screen.getByRole('button', { name: 'Expand over the window' })
    expect(button).toHaveClass('mac-button')
    expect(button).toHaveAttribute('data-variant', 'ghost')
    expect(button).toHaveAttribute('data-size', 'icon')
    expect(button).toHaveAttribute('title', 'Expand over the window')
    expect(button).not.toHaveAttribute('aria-disabled')
    expect(button).not.toHaveAttribute('aria-pressed')
    fireEvent.click(button)
    expect(onClick).toHaveBeenCalledOnce()
  })

  it('stays focusable when off for a reason, shows the reason, and does nothing', async () => {
    const user = userEvent.setup()
    const onClick = vi.fn()
    render(
      <IconButton
        icon={Maximize2}
        label="Dock beside the chat"
        offReason="No room beside the chat at this window size"
        onClick={onClick}
      />,
    )
    const button = screen.getByRole('button', { name: 'Dock beside the chat' })
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).not.toBeDisabled()
    expect(button).toHaveAttribute('title', 'No room beside the chat at this window size')
    await user.tab()
    expect(button).toHaveFocus()
    await user.keyboard('{Enter}')
    await user.keyboard(' ')
    await user.click(button)
    expect(onClick).not.toHaveBeenCalled()
  })

  it('keeps focus while busy: aria-disabled, the label as tooltip, and clicks do nothing', async () => {
    const user = userEvent.setup()
    const onClick = vi.fn()
    const view = render(<IconButton icon={Maximize2} label="Reload" onClick={onClick} />)
    const button = screen.getByRole('button', { name: 'Reload' })
    act(() => button.focus())
    view.rerender(<IconButton icon={Maximize2} label="Reload" busy onClick={onClick} />)
    expect(button).toHaveFocus()
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).not.toBeDisabled()
    expect(button).toHaveAttribute('title', 'Reload')
    await user.keyboard('{Enter}')
    await user.click(button)
    expect(onClick).not.toHaveBeenCalled()
  })

  it('reports a pressed toggle and passes the in-flight disabled through', () => {
    render(
      <>
        <IconButton icon={Maximize2} label="Toggle" pressed />
        <IconButton icon={Maximize2} label="Reload" disabled />
      </>,
    )
    expect(screen.getByRole('button', { name: 'Toggle' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: 'Reload' })).toBeDisabled()
  })
})

describe('LinkButton', () => {
  it('is a text button that does its one thing', () => {
    const onClick = vi.fn()
    render(<LinkButton onClick={onClick}>Try again</LinkButton>)
    const button = screen.getByRole('button', { name: 'Try again' })
    expect(button).toHaveClass('wsp-link')
    expect(button).toHaveAttribute('type', 'button')
    fireEvent.click(button)
    expect(onClick).toHaveBeenCalledOnce()
  })
})
