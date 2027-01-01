// Going to another page plays its entrance on the main area, whichever page it is; going
// from chat to chat does not, where only the conversation comes in.
import { stubMatchMedia } from '@/test/web'
import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { use } from 'react'
import { beforeEach, expect, it } from 'vitest'
import { renderRoutes } from '@/test/render-web'
import { resetShellState, sessionRow, shellRpc } from '@/test/web-shell'
import { MotionContext } from '@/web/motion/motion-state'
import { MotionProvider } from '@/web/motion/MotionProvider'
import { Shell } from '@/web/shell/Shell'
import { CREATED } from '@/web/shell/use-destination'
import { PHONE_QUERY } from '@/web/shell/use-media-query'
import { webRouteChildren } from './routes'

const played: string[] = []
Object.defineProperty(HTMLElement.prototype, 'animate', {
  configurable: true,
  value(this: HTMLElement) {
    played.push(this.id || this.getAttribute('role') || this.className)
    return { cancel() {} }
  },
})

/** In the page once the library that moves things has loaded. */
const Ready = () => (use(MotionContext).loaded ? <i data-testid="ready" /> : null)

beforeEach(() => {
  resetShellState()
  // The setup of the tests asks for reduced motion.
  stubMatchMedia(() => false)
})

function renderConsole(path: string) {
  const rpc = shellRpc([sessionRow('agent:main:webchat:a'), sessionRow('agent:main:webchat:b')])
    .handle('chat.history', { messages: [], has_more: false })
    .handle('sessions.messages.subscribe', { subscribed: true, current_stream_seq: 0 })
  const element = (
    <MotionProvider>
      <Ready />
      <Shell />
    </MotionProvider>
  )
  return renderRoutes([{ path: '/', element, children: webRouteChildren }], {
    initialEntries: [path],
    rpc,
  })
}

it('plays once for each page, and not on the main area between two chats', async () => {
  const { router, rpc } = renderConsole('/home')
  await screen.findByRole('heading', { level: 1 })
  await screen.findByTestId('ready')

  const go = async (path: string) => {
    played.length = 0
    await act(() => router.navigate(path))
  }
  for (const path of ['/inbox', '/sessions', '/home', '/chat/main/webchat/a']) {
    await go(path)
    await waitFor(() => expect(played, path).toContain('main-content'), { timeout: 5000 })
    expect(played.filter((id) => id === 'main-content')).toHaveLength(1)
  }
  // A conversation waits until it is there, and comes in once.
  let answer = () => {}
  rpc.handle('chat.history', async () => {
    await new Promise<void>((done) => (answer = done))
    return { messages: [], has_more: false }
  })
  await go('/chat/main/webchat/b')
  await waitFor(() => expect(rpc.callsTo('chat.history').at(-1)?.sessionKey).toMatch(/:b$/))
  expect(played).toEqual([])
  await act(async () => answer())
  await waitFor(() => expect(played).toContain('log'))
  expect(played).not.toContain('main-content')
})

it('does not play for the chat that New session just made', async () => {
  const { router } = renderConsole('/new')
  await screen.findByRole('textbox', { name: 'First message' })
  await screen.findByTestId('ready')
  played.length = 0
  await act(() => router.navigate('/chat/main/webchat/a', { state: CREATED }))
  await screen.findByRole('log')
  await act(() => new Promise((done) => setTimeout(done, 50)))
  expect(played.filter((id) => id === 'main-content' || id === 'log')).toEqual([])
  // The next one comes in again.
  await act(() => router.navigate('/chat/main/webchat/b'))
  await waitFor(() => expect(played).toContain('log'))
})

it('on a phone, opening a page plays it and closing it plays the page under it', async () => {
  stubMatchMedia((query) => query === PHONE_QUERY)
  const user = userEvent.setup()
  renderConsole('/home')
  await screen.findByTestId('ready')
  await screen.findByRole('heading', { level: 1 })
  const bar = within(screen.getByRole('navigation'))
  played.length = 0
  await user.click(bar.getByRole('button', { name: 'More' }))
  const page = await screen.findByRole('region', { name: 'More' })
  // Its fade and its rise, and nothing of the page it covers.
  expect(played).toEqual([page.className, page.className])
  // From one to the other without the page under them.
  played.length = 0
  await user.click(bar.getByRole('button', { name: 'Sessions' }))
  await waitFor(() => expect(page).not.toBeInTheDocument())
  expect(played).not.toContain('main-content')
  played.length = 0
  await user.click(bar.getByRole('button', { name: 'Sessions' }))
  await waitFor(() => expect(played).toEqual(['main-content']))
  // What goes is gone at once: two pages are never drawn together.
  expect(document.querySelector('.phone-page')).toBeNull()
})
