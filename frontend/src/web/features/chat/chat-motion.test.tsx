// What moves in a chat, and what never does: each message and each part comes once and only
// while one looks, and a request finds everything standing.
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it } from 'vitest'
import { useApprovals } from '@/services/approval-monitor'
import type { FakeRpc } from '@/test/fake-rpc'
import { renderRoutes } from '@/test/render-web'
import {
  assistantRow,
  CHAT_PATH,
  chatRpc,
  emit,
  KEY,
  resetChatState,
  userRow,
} from '@/test/web-chat'
import { finishAll, letThingsMove, moves, withMotion } from '@/test/web-motion'
import { webRouteChildren } from '@/web/app/routes'
import { Shell } from '@/web/shell/Shell'

beforeEach(() => {
  resetChatState()
  letThingsMove()
})

async function open(rpc: FakeRpc = chatRpc(), path = CHAT_PATH) {
  const view = renderRoutes(
    [{ path: '/', element: withMotion(<Shell />), children: webRouteChildren }],
    { initialEntries: [path], rpc },
  )
  await screen.findByTestId('motion-ready')
  return view
}
async function openChat(rpc?: FakeRpc) {
  const view = await open(rpc)
  await screen.findByRole('textbox', { name: 'Message' }, { timeout: 5000 })
  await waitFor(() => expect(log()).not.toHaveAttribute('aria-busy'))
  // The page and the conversation have come in.
  act(finishAll)
  return { ...view, user: userEvent.setup() }
}
const log = () => screen.getByRole('log')
const field = () => screen.getByRole('textbox', { name: 'Message' })
const done = (rpc: FakeRpc) => emit(rpc, 'done', { text: 'ok', outcome: { kind: 'completed' } })
const ask = () =>
  act(async () =>
    useApprovals
      .getState()
      .upsert({ id: 'ap', namespace: 'exec', toolName: 'bash', sessionKey: KEY, command: 'ls' }),
  )
const queueBox = () => document.querySelector<HTMLElement>('.chat-queue')
async function queued(rpc: FakeRpc, ...texts: string[]) {
  const view = await openChat(rpc)
  emit(rpc, 'text_delta', { text: 'working' })
  for (const text of texts) {
    await view.user.type(field(), text)
    await view.user.click(screen.getByRole('button', { name: 'Queue' }))
  }
  return view
}

describe('a message', () => {
  it('comes in once, and not again when its turn ends', async () => {
    const rpc = chatRpc()
    const { user } = await openChat(rpc)
    await user.type(field(), 'Go on{Enter}')
    const bubble = within(log()).getByText('Go on').closest<HTMLElement>('[data-role="user"]')!
    expect(bubble).toHaveClass('chat-enter-user')
    emit(rpc, 'text_delta', { text: 'Fine' })
    rpc.handle('chat.history', {
      messages: [userRow('u1', 'Go on'), assistantRow('a1', 'Fine')],
      has_more: false,
    })
    done(rpc)
    await waitFor(() => expect(rpc.callsTo('chat.history').length).toBeGreaterThan(1))
    await act(async () => {})
    // The very element: one that was drawn anew would come in a second time.
    const now = () => within(log()).getByText('Go on').closest('[data-role="user"]')
    expect(now()).toBe(bubble)
    // Nor when the next one starts: drawn anew, it has a guessed height for a moment.
    await user.type(field(), 'And then{Enter}')
    await within(log()).findByText('And then')
    expect(now()).toBe(bubble)
    // It is skipped out of sight from now on, at the height it had: it said so before.
    const [first, second] = log().querySelectorAll('article')
    expect(first!.className).toContain('content-visibility:auto')
    expect(second!.className).not.toContain('content-visibility:auto')
    for (const turn of [first!, second!])
      expect(turn.className).toContain('contain-intrinsic-size:auto_200px')
  })

  it('does not come in when it was there before one looked, nor does a turn that runs', async () => {
    const rpc = chatRpc([userRow('u1', 'Before')]).handle('sessions.messages.subscribe', {
      subscribed: true,
      current_stream_seq: 3,
      replay_complete: true,
      in_flight_run: { run_id: 'r', task_id: 'r', text: '', through_stream_seq: 3, started_at: 1 },
    })
    await openChat(rpc)
    await within(log()).findByText('Working on it')
    expect(log().querySelector('.chat-enter-user, .chat-ident.chat-enter')).toBeNull()
    expect(within(log()).getByText('Working on it').closest('.chat-enter')).toBeNull()
  })

  it('leaves the line of the working dots to the answer, and not to a tool', async () => {
    const rpc = chatRpc()
    const { user } = await openChat(rpc)
    await user.type(field(), 'Go on{Enter}')
    const line = log().querySelector('.chat-thinking')
    expect(line).toHaveTextContent('Working on it')
    emit(rpc, 'tool_use_start', { tool_use_id: 't', tool_name: 'bash' })
    // Empty, and still there: nothing goes up and down with each call.
    expect(log().querySelector('.chat-thinking')).toBe(line)
    expect(line).toBeEmptyDOMElement()
    emit(rpc, 'text_delta', { text: 'Here it is' })
    await waitFor(() => expect(line).not.toBeInTheDocument())
  })
})

describe('what one opened', () => {
  it('stays open when the turn ends', async () => {
    const rpc = chatRpc()
    const { user } = await openChat(rpc)
    await user.type(field(), 'Go on{Enter}')
    for (const id of ['a', 'b']) {
      emit(rpc, 'tool_use_start', { tool_use_id: id, tool_name: 'bash' })
      emit(rpc, 'tool_result', { tool_use_id: id, tool_name: 'bash', result: 'ok' })
    }
    emit(rpc, 'text_delta', { text: 'Done' })
    const summary = () => within(log()).getByRole('button', { name: /2 tools/ })
    await user.click(summary())
    expect(moves().join()).toContain('height 0px>')
    const tool = (id: string) => [
      { type: 'tool_use', tool_use_id: id, name: 'bash', input: {} },
      { type: 'tool_result', tool_use_id: id, name: 'bash', result: 'ok', is_error: false },
    ]
    rpc.handle('chat.history', {
      messages: [
        userRow('u1', 'Go on'),
        assistantRow('a1', 'Done', {
          tool_calls: [...tool('a'), ...tool('b'), { type: 'text', text: 'Done' }],
        }),
      ],
      has_more: false,
    })
    done(rpc)
    await within(log()).findByText(/^Worked for/)
    await act(async () => {})
    expect(summary()).toHaveAttribute('aria-expanded', 'true')
  })
})

describe('the queue', () => {
  it('closes up when a message is taken out of it, and closes with the last', async () => {
    const { user } = await queued(chatRpc([userRow('u1', 'go')]), 'one', 'two')
    const rows = () =>
      [...queueBox()!.querySelectorAll('li')].map(
        (li) => `${li.textContent}${li.hasAttribute('inert') ? '-' : ''}`,
      )
    await user.click(screen.getByRole('button', { name: 'Remove queued message 1' }))
    expect(rows()).toEqual(['one-', 'two'])
    await waitFor(() => expect(rows()).toEqual(['two']))
    await user.click(screen.getByRole('button', { name: 'Edit queued message 1' }))
    expect(field()).toHaveValue('two')
    expect(queueBox()).toHaveAttribute('inert')
    await waitFor(() => expect(queueBox()).toBeNull())
  })

  it('gives a message to the chat in one step, and the conversation never goes back', async () => {
    const before = [userRow('u1', 'Before'), assistantRow('a1', 'Fine')]
    const rpc = chatRpc(before)
    const { user } = await openChat(rpc)
    await user.type(field(), 'Go on{Enter}')
    await user.type(field(), 'And this')
    await user.click(screen.getByRole('button', { name: 'Queue' }))
    rpc.handle('chat.history', {
      messages: [...before, userRow('u2', 'Go on'), assistantRow('a2', 'ok')],
      has_more: false,
    })
    // jsdom has no layout: 400 for the view, less 70 for the queue, and 300 for each turn.
    const view = log()
    let top = 600 - 330
    const height = () => 400 - (queueBox() ? 70 : 0)
    const end = () => Math.max(0, view.querySelectorAll('article').length * 300 - height())
    Object.defineProperties(view, {
      clientHeight: { get: height },
      scrollHeight: { get: () => end() + height() },
      scrollTop: {
        get: () => (top = Math.min(top, end())),
        set: (to) => (top = Math.min(to, end())),
      },
    })
    view.scrollTo = ((to: ScrollToOptions) => (view.scrollTop = to.top!)) as typeof view.scrollTo
    const seen: string[] = []
    const tops: number[] = []
    const look = () => {
      const inChat = within(view).queryByText('And this') ? 'chat' : ''
      const now = `${queueBox() ? 'queue' : ''}${inChat}`
      if (seen.at(-1) !== now) seen.push(now)
      tops.push(view.scrollTop)
    }
    const watch = new MutationObserver(look)
    watch.observe(document.body, { childList: true, subtree: true })
    done(rpc)
    await waitFor(() => expect(rpc.callsTo('chat.send')).toHaveLength(2), { timeout: 3000 })
    await act(() => new Promise((next) => setTimeout(next, 400)))
    watch.disconnect()
    // Never in both, never in neither.
    expect(seen).toEqual(['queue', 'chat'])
    expect(tops).toEqual([...tops].sort((a, b) => a - b))
    expect(view.scrollTop).toBe(end())
  })
})

describe('a reader who scrolled up', () => {
  it('is not pulled down by a queued message that goes out, but by one he sends', async () => {
    const rpc = chatRpc([userRow('u1', 'go')])
    const { user } = await queued(rpc, 'And this')
    const view = log()
    let top = 900
    Object.defineProperties(view, {
      clientHeight: { get: () => 400 },
      scrollHeight: { get: () => 1300 },
      scrollTop: { get: () => top, set: (to) => (top = Math.min(to, 900)) },
    })
    view.scrollTo = ((to: ScrollToOptions) => (view.scrollTop = to.top!)) as typeof view.scrollTo
    act(() => {
      view.dispatchEvent(new WheelEvent('wheel', { deltaY: -100 }))
      view.scrollTop = 500
      view.dispatchEvent(new Event('scroll'))
    })
    done(rpc)
    await waitFor(() => expect(rpc.callsTo('chat.send')).toHaveLength(1), { timeout: 3000 })
    await act(async () => {})
    expect(view.scrollTop).toBe(500)
    expect(screen.getByRole('button', { name: 'Latest' })).toBeVisible()
    done(rpc)
    await user.type(field(), 'By hand{Enter}')
    await waitFor(() => expect(view.scrollTop).toBe(900))
  })
})

describe('the first message', () => {
  const START = 'agent:main:webchat:n1'
  async function begin(rpc: FakeRpc) {
    let answer: (page: unknown) => void = () => {}
    rpc
      .handle('sessions.create', { key: START })
      .handle('chat.send', { ok: true, task_id: 'run-1' })
      .handle('chat.history', () => new Promise((done) => (answer = done)))
    const view = await open(rpc, '/new')
    const user = userEvent.setup()
    await user.type(await screen.findByRole('textbox', { name: 'First message' }), 'Plan it')
    await waitFor(() => expect(screen.getByRole('button', { name: 'Start' })).toBeEnabled())
    act(finishAll)
    /** What the chat shows each time the page was drawn, from its first drawing on. */
    const seen: string[] = []
    const watch = new MutationObserver(() => {
      const chat = screen.queryByRole('log')
      if (chat) seen.push(chat.querySelector('[data-role="user"]')?.className ?? 'nothing')
    })
    watch.observe(document.body, { childList: true, subtree: true })
    await user.click(screen.getByRole('button', { name: 'Start' }))
    await screen.findByRole('log', {}, { timeout: 5000 })
    await act(async () => {})
    watch.disconnect()
    return { ...view, seen, answer: (page: unknown) => act(async () => answer(page)) }
  }

  it('stands in the first drawing of the chat it opens, before its history has come', async () => {
    const rpc = chatRpc()
    const { seen, answer } = await begin(rpc)
    expect(seen.length).toBeGreaterThan(0)
    for (const classes of seen) expect(classes).toBe('chat-user items-end')
    expect(log()).toHaveTextContent('Working on it')
    expect(log()).not.toHaveAttribute('aria-busy')
    expect(moves()).toEqual([])

    const key = rpc.callsTo('chat.send')[0]!.idempotency_key
    await answer({ messages: [{ ...userRow('u1', 'Plan it'), idempotency_key: key }] })
    expect(within(log()).getAllByText('Plan it')).toHaveLength(1)
  })

  it('is given once: a chat that is opened again shows what the gateway has', async () => {
    const rpc = chatRpc()
    const { router } = await begin(rpc)
    await act(() => router.navigate('/home'))
    await waitFor(() => expect(document.querySelector('.chat-scroller')).toBeNull())
    await act(() => router.navigate('/chat/main/webchat/n1'))
    await screen.findByRole('log')
    expect(within(log()).queryByText('Plan it')).toBeNull()
  })
})

describe('the side panel', () => {
  const panel = () => document.querySelector<HTMLElement>('.ws-panel')

  it('comes in beside the chat, and goes out over it', async () => {
    const { user } = await openChat()
    await user.click(screen.getByRole('button', { name: 'Show workspace panel' }))
    // There from the first moment, if faint: the chat has made its room already.
    expect(Number(panel()!.style.opacity)).toBeGreaterThan(0)
    expect(panel()!.style.transform).toContain('translateX')
    await waitFor(() => expect(panel()!.style.transform).toBe('none'))
    await user.click(screen.getByRole('button', { name: 'Hide panel' }))
    expect(panel()).toHaveAttribute('inert')
    await waitFor(() => expect(panel()).toBeNull())
  })
})

describe('while a request waits', () => {
  it('the queue, the menu of commands and the panel come and go at once', async () => {
    const { user } = await queued(chatRpc([userRow('u1', 'go')]), 'one', 'two')
    await user.click(screen.getByRole('button', { name: 'Show workspace panel' }))
    await ask()
    await user.click(screen.getByRole('button', { name: 'Remove queued message 1' }))
    expect(queueBox()!.querySelectorAll('li')).toHaveLength(1)
    await user.click(screen.getByRole('button', { name: 'Remove queued message 1' }))
    expect(queueBox()).toBeNull()
    await user.type(field(), '/comp')
    expect(screen.getByRole('listbox', { name: 'Slash commands' })).toBeInTheDocument()
    await user.keyboard('{Escape}')
    expect(document.querySelector('.chat-slash')).toBeNull()
    await user.click(screen.getByRole('button', { name: 'Hide panel' }))
    expect(document.querySelector('.ws-panel')).toBeNull()
    expect(moves()).toEqual([])
  })

  it('what was on its way when it came has arrived', async () => {
    const { user } = await queued(chatRpc([userRow('u1', 'go')]), 'one')
    act(finishAll)
    await user.click(screen.getByRole('button', { name: 'Show workspace panel' }))
    await user.click(screen.getByRole('button', { name: 'Remove queued message 1' }))
    expect(queueBox()).not.toBeNull()
    await ask()
    expect(queueBox()).toBeNull()
    const panel = document.querySelector<HTMLElement>('.ws-panel')!
    await waitFor(() => expect(panel.style.transform).toBe('none'), { timeout: 100 })
    expect(moves()).toEqual([])
  })
})
