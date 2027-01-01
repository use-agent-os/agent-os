// A session that goes leaves the list with a movement; a filter shows its result at once.
import { stubMatchMedia } from '@/test/web'
import { act, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { use } from 'react'
import { beforeEach, expect, it } from 'vitest'
import { renderWeb } from '@/test/render-web'
import { resetShellState, sessionRow, shellRpc } from '@/test/web-shell'
import { MotionContext } from '@/web/motion/motion-state'
import { MotionProvider } from '@/web/motion/MotionProvider'
import { SessionList } from './SessionList'

/** In the page once the library that moves things has loaded. */
const Ready = () => (use(MotionContext).loaded ? <i data-testid="ready" /> : null)

/** The rows there are, one that is on its way in brackets. */
const rows = () =>
  [...document.querySelectorAll<HTMLElement>('li[data-session-key]')].map((row) => {
    const name = row.dataset.sessionKey!.split(':').at(-1)
    return row.inert || !['', '1'].includes(row.style.opacity) ? `(${name})` : name
  })

beforeEach(() => {
  resetShellState()
  // The setup of the tests asks for reduced motion.
  stubMatchMedia(() => false)
})

it('moves when a session goes, and not when the agent of the filter changes', async () => {
  const user = userEvent.setup()
  const sessions = [
    sessionRow('agent:main:webchat:a'),
    sessionRow('agent:research:webchat:b'),
    sessionRow('agent:main:webchat:c'),
  ]
  const { rpc } = renderWeb(
    <MotionProvider>
      <Ready />
      <SessionList />
    </MotionProvider>,
    { rpc: shellRpc(sessions) },
  )
  await screen.findByTestId('ready')
  await waitFor(() => expect(rows()).toEqual(['a', 'b', 'c']))

  // The list right after each choice, before anything had the time to move.
  const choose = async (from: string | RegExp, name: string) => {
    await user.click(await screen.findByRole('button', { name: from }))
    const item = await screen.findByRole('menuitemradio', { name })
    act(() => item.click())
    return rows()
  }
  expect(await choose('Filter by agent', 'research')).toEqual(['b'])
  expect(await choose(/^Filter by agent/, 'main')).toEqual(['a', 'c'])
  expect(await choose(/^Filter by agent/, 'All agents')).toEqual(['a', 'b', 'c'])

  sessions.splice(1, 1)
  act(() => rpc.emit('sessions.changed', {}))
  await waitFor(() => expect(rows()).toEqual(['a', '(b)', 'c']))
  await waitFor(() => expect(rows()).toEqual(['a', 'c']))
})
