// Whatever goes away in the composer moves the answers above it. The second click of a
// double click on it must not answer (shell/answer-press.ts).
import '@/test/web'
import { act, screen, within } from '@testing-library/react'
import userEvent, { type UserEvent } from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { approvalMonitor, useApprovals } from '@/services/approval-monitor'
import { answersFree } from '@/test/render-web'
import { KEY, chatRpc, openChat, resetChatState, userRow } from '@/test/web-chat'

const resolve = vi.fn<typeof approvalMonitor.resolve>()
beforeEach(() => {
  resetChatState()
  resolve.mockReset().mockResolvedValue(null)
  vi.spyOn(approvalMonitor, 'resolve').mockImplementation(resolve)
})
afterEach(() => vi.restoreAllMocks())

const running = () =>
  chatRpc([userRow('u1', 'go')]).handle('chat.history', {
    messages: [userRow('u1', 'go')],
    has_more: false,
    newest_cursor: '1|x',
    in_flight_run: { text: 'working', through_stream_seq: 0, started_at: 1 },
  })
const button = (name: string | RegExp) => screen.findByRole('button', { name })
const LONG = Array.from({ length: 9 }, (_, i) => `echo ${i}`).join('\n')

interface Case {
  running?: boolean
  command?: string
  prepare?(user: UserEvent, composer: HTMLElement): Promise<unknown>
  target(): Promise<HTMLElement>
}
const CASES: Record<string, Case> = {
  'the X of an attachment': {
    prepare: (user) =>
      user.upload(
        document.querySelector<HTMLInputElement>('input[type="file"]')!,
        new File(['x'], 'notes.txt', { type: 'text/plain' }),
      ),
    target: () => button('Remove notes.txt'),
  },
  'a slash command': {
    prepare: (user, composer) => user.type(composer, '/'),
    target: () => screen.findByRole('option', { name: /compact/ }),
  },
  'the X of a queued message': {
    running: true,
    prepare: (user, composer) => user.type(composer, 'later{Enter}'),
    target: () => button('Remove queued message 1'),
  },
  Send: {
    prepare: (user, composer) => user.type(composer, 'go on'),
    target: () => button('Send'),
  },
  Details: { target: () => button('Details') },
  'Show less': {
    command: LONG,
    prepare: async (user) => user.click(await button(/^Show all/)),
    target: () => button('Show less'),
  },
}

describe('a double click with a request waiting', () => {
  it.each(Object.entries(CASES))('on %s answers nothing', async (_, test) => {
    const user = userEvent.setup()
    if (test.command) {
      vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(216)
    }
    const { composer } = await openChat(test.running ? running() : chatRpc())
    act(() =>
      useApprovals.getState().upsert({
        id: 'ap',
        namespace: 'exec',
        toolName: 'exec_command',
        sessionKey: KEY,
        command: test.command ?? 'rm -rf build',
      }),
    )
    const allow = await button('Always allow')
    await test.prepare?.(user, composer)
    const target = await test.target()
    await answersFree()
    await user.click(target)
    const focus = document.activeElement
    // What lies there now, for every answer that it could be.
    for (const answer of within(allow.parentElement!).getAllByRole('button')) {
      if (answer.dataset.act !== 'reason') await user.click(answer)
    }
    expect(resolve).not.toHaveBeenCalled()
    // Nor is the focus left on an answer, for the next Enter to send it.
    expect(focus?.isConnected ? focus : document.body).toBe(document.activeElement)
    await answersFree()
    await user.keyboard('{Enter}')
    expect(resolve).not.toHaveBeenCalled()
    await answersFree()
    await user.click(allow)
    expect(resolve).toHaveBeenCalledTimes(1)
  })
})
