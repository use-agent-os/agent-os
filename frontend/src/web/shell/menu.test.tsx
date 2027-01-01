// The menu on both sizes: what it reaches, what it marks, and the phone's bar
// with the pages that open above it.
import '@/test/web'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { t } from '@/i18n'
import { stubMatchMedia } from '@/test/web'
import { renderShell, resetShellState, sessionRow, shellRpc } from '@/test/web-shell'
import { DESTINATION_ROUTES } from '@/web/app/routes'
import { PAGES } from './pages'
import { PHONE_QUERY } from './use-media-query'

const originalMatchMedia = window.matchMedia

beforeEach(resetShellState)
afterEach(() => {
  window.matchMedia = originalMatchMedia
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const KEY = 'agent:main:webchat:a'
const rows = () =>
  shellRpc([sessionRow(KEY, { display_name: 'Phone chat', active_task: { status: 'running' } })])

function phone() {
  stubMatchMedia((q) => q === PHONE_QUERY || q.includes('prefers-reduced-motion'))
}

/** A window that starts as a phone's and changes. */
function resizable() {
  let narrow = true
  const heard = new Set<() => void>()
  window.matchMedia = (media: string) =>
    ({
      get matches() {
        return media === PHONE_QUERY && narrow
      },
      media,
      addEventListener: (_: string, fn: () => void) => heard.add(fn),
      removeEventListener: (_: string, fn: () => void) => heard.delete(fn),
    }) as unknown as MediaQueryList
  return (to: 'phone' | 'wide') =>
    act(() => {
      narrow = to === 'phone'
      heard.forEach((fn) => fn())
    })
}

const menu = () => screen.getByRole('navigation', { name: 'Main navigation' })
const barItem = (name: string | RegExp, role = 'button') => within(menu()).getByRole(role, { name })
const main = () => document.getElementById('main-content')!
// Home has a region called Sessions of its own.
type Page = 'Sessions' | 'More'
const region = (name: Page) => ({ name: name === 'Sessions' ? 'Session list' : name })
const openPage = async (user: ReturnType<typeof userEvent.setup>, name: Page) => {
  await user.click(barItem(name))
  return screen.findByRole('region', region(name))
}
const closed = (name: Page) =>
  waitFor(() => expect(screen.queryByRole('region', region(name))).not.toBeInTheDocument())

/** One address per destination, as a user would have it open. */
const ADDRESSES = DESTINATION_ROUTES.map((route) =>
  `/${route.path}`.replace(':agent/*', 'main/webchat/a').replace(':section', 'channels'),
).filter((path) => path !== '/chat')

describe('where the user is', () => {
  const marked = () =>
    [...menu().querySelectorAll('[aria-current]')].map((el) => el.getAttribute('aria-label'))
  const own: Record<string, string> = Object.fromEntries(
    PAGES.map((page) => [page.path, t(page.titleKey)]),
  )

  it.each(ADDRESSES)('the rail marks one item on %s', async (path) => {
    renderShell(path, rows())
    await screen.findByRole('navigation', { name: 'Main navigation' })
    const expected = path.startsWith('/settings') ? 'Settings' : (own[path] ?? 'Sessions')
    expect(marked()).toEqual([expected])
  })

  it.each(ADDRESSES)('the bar marks one item on %s', async (path) => {
    phone()
    renderShell(path, rows())
    const expected =
      path === '/home' || path === '/inbox'
        ? own[path]
        : /^\/(chat|new|sessions)/.test(path)
          ? 'Sessions'
          : 'More'
    expect(marked()).toEqual([expected])
  })

  // jsdom lays nothing out: items of 40 px in a box of the given height, scrolled as it is.
  function lay(boxHeight: number) {
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: Element,
    ) {
      const box = this.closest('.rail-pages')
      if (!box) return new DOMRect()
      if (box === this) return new DOMRect(0, 100, 60, boxHeight)
      const at = [...box.children].indexOf(this)
      return new DOMRect(0, 108 + at * 40 - box.scrollTop, 44, 40)
    })
  }
  const pagesBox = () => document.querySelector<HTMLElement>('.rail-pages')!

  it('a low window shows the marked item, by moving only the pages of the rail', async () => {
    const elsewhere = vi.spyOn(Element.prototype, 'scrollIntoView')
    lay(136)
    const { router } = renderShell('/home')
    await screen.findByRole('navigation', { name: 'Main navigation' })
    // Home is in sight as it is.
    expect(pagesBox().scrollTop).toBe(0)
    await act(() => router.navigate('/timeline'))
    // Eight pixels of the box fade out at either end.
    await waitFor(() => {
      const { top, bottom } = barItem('Timeline', 'link').getBoundingClientRect()
      expect([top >= 108, bottom <= 228]).toEqual([true, true])
    })
    await act(() => router.navigate('/home'))
    await waitFor(() => {
      const { top, bottom } = barItem('Home', 'link').getBoundingClientRect()
      expect([top >= 108, bottom <= 228]).toEqual([true, true])
    })
    expect(elsewhere.mock.contexts.filter((el) => menu().contains(el as Node))).toEqual([])
  })

  it('a window with room for every item never moves them', async () => {
    lay(600)
    const { router } = renderShell('/home')
    await screen.findByRole('navigation', { name: 'Main navigation' })
    await act(() => router.navigate('/timeline'))
    expect(pagesBox().scrollTop).toBe(0)
  })

  it('an open pane is no second mark on another page', async () => {
    renderShell('/usage')
    expect(await screen.findByTestId('list-pane')).toBeInTheDocument()
    const sessions = barItem('Sessions')
    expect(sessions).toHaveAttribute('aria-pressed', 'true')
    expect(sessions).not.toHaveAttribute('aria-current')
  })

  it('an unknown address marks nothing', async () => {
    renderShell('/nowhere')
    await screen.findByText('Page not found')
    expect(marked()).toEqual([])
  })
})

describe('every page is reachable', () => {
  const links = (root: HTMLElement) =>
    [...root.querySelectorAll('a')].map((a) => a.getAttribute('href'))

  it('from the rail or the pane', async () => {
    renderShell('/chat/main/webchat/a', rows())
    const pane = await screen.findByTestId('list-pane')
    const reached = [...links(menu()), ...links(pane)]
    for (const page of PAGES) expect(reached, page.id).toContain(page.path)
    expect(within(pane).getByRole('link', { name: /^View all/ })).toHaveAttribute(
      'href',
      '/sessions',
    )
    expect(reached).toContain('/settings')
  })

  it('from the bar or More on a phone, with the counts', async () => {
    phone()
    const user = userEvent.setup()
    renderShell('/home', rows())
    const more = await openPage(user, 'More')
    const reached = [...links(menu()), ...links(more)]
    for (const page of PAGES) expect(reached, page.id).toContain(page.path)
    expect(reached).toContain('/settings')
    // Nothing twice: what the bar holds is not in More.
    expect(new Set(reached).size).toBe(reached.length)
    expect(
      await within(more).findByRole('link', { name: /^Sessions\s*1 running,\s*1$/ }),
    ).toHaveAccessibleDescription('Search, filter and manage every session')
  })

  it('More has the AgentOS mark beside its title, and the bar has none', async () => {
    phone()
    renderShell('/home')
    const more = await openPage(userEvent.setup(), 'More')
    const title = within(more).getByRole('heading', { name: 'More' })
    expect(title.firstElementChild).toHaveClass('shell-brand-mark')
    expect(title.firstElementChild).toHaveAttribute('aria-hidden', 'true')
    expect(menu().querySelector('.shell-brand-mark')).toBeNull()
  })

  it('More moves between its rows with the arrow keys, Home and End', async () => {
    phone()
    const user = userEvent.setup()
    renderShell('/home')
    const more = await openPage(user, 'More')
    act(() => within(more).getByRole('link', { name: 'Task Manager' }).focus())
    await user.keyboard('{ArrowDown}')
    expect(within(more).getByRole('link', { name: 'GitHub' })).toHaveFocus()
    await user.keyboard('{End}')
    expect(within(more).getByRole('button', { name: /^Status and account/ })).toHaveFocus()
    await user.keyboard('{Home}')
    expect(within(more).getByRole('button', { name: 'Search' })).toHaveFocus()
    await user.keyboard('{ArrowUp}')
    expect(within(more).getByRole('button', { name: /^Status and account/ })).toHaveFocus()
  })
})

describe('the filter by agent and the status menu', () => {
  it.each(['wide', 'phone'])('open on a %s screen', async (size) => {
    if (size === 'phone') phone()
    const user = userEvent.setup()
    const { router } = renderShell('/usage')
    const root = size === 'phone' ? await openPage(user, 'More') : menu()
    await user.click(await within(root).findByRole('button', { name: /^Status and account: / }))
    const status = await screen.findByRole('menu')
    expect(within(status).getByTestId('truth-summary')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('menu')).not.toBeInTheDocument())
    // That Escape was the menu's: More is still there.
    if (size === 'phone') expect(screen.getByRole('region', { name: 'More' })).toBeInTheDocument()

    const list =
      size === 'phone' ? await openPage(user, 'Sessions') : screen.getByTestId('list-pane')
    await user.click(await within(list).findByRole('button', { name: 'Filter by agent' }))
    await user.click(await screen.findByRole('menuitemradio', { name: 'research' }))
    const agent = await within(list).findByRole('button', { name: 'Filter by agent: research' })
    await user.click(agent)
    await user.click(await screen.findByRole('menuitem', { name: 'Manage agents' }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/agents'))
    if (size === 'phone') await closed('Sessions')
    await waitFor(() => expect(main()).toHaveFocus())
  })
})

describe('the phone’s pages', () => {
  it('Sessions closes on choosing one, and the focus goes into the main area', async () => {
    phone()
    const user = userEvent.setup()
    const { router } = renderShell('/home', rows())
    const list = await openPage(user, 'Sessions')
    expect(main()).toHaveAttribute('inert')
    expect(list).toHaveFocus()
    expect(barItem('Sessions')).toHaveAttribute('aria-expanded', 'true')
    await user.click(await within(list).findByRole('link', { name: /Phone chat/ }))
    await closed('Sessions')
    expect(router.state.location.pathname).toBe('/chat/main/webchat/a')
    expect(main()).not.toHaveAttribute('inert')
    await waitFor(() => expect(main()).toHaveFocus())
    // The list took no place of its own in the history.
    await act(() => router.navigate(-1))
    expect(router.state.location.pathname).toBe('/home')
    expect(screen.queryByRole('region', region('Sessions'))).not.toBeInTheDocument()
  })

  it('choosing what is already open only closes the page', async () => {
    phone()
    const user = userEvent.setup()
    const { router } = renderShell('/home', rows())
    await act(() => router.navigate('/chat/main/webchat/a'))
    const list = await openPage(user, 'Sessions')
    await user.click(await within(list).findByRole('link', { name: /Phone chat/ }))
    await closed('Sessions')
    await waitFor(() => expect(main()).toHaveFocus())
    await act(() => router.navigate(-1))
    expect(router.state.location.pathname).toBe('/home')
  })

  it('More closes on choosing a page, and on New session from the bar', async () => {
    phone()
    const user = userEvent.setup()
    const { router } = renderShell('/home')
    await user.click(
      within(await openPage(user, 'More')).getByRole('link', { name: 'Task Manager' }),
    )
    await closed('More')
    expect(router.state.location.pathname).toBe('/tasks')
    await waitFor(() => expect(main()).toHaveFocus())
    await openPage(user, 'More')
    await user.click(barItem('New session'))
    await closed('More')
    expect(router.state.location.pathname).toBe('/new')
  })

  it.each(['Sessions', 'More'] as const)(
    '%s closes on Escape, on Back and on its own item, back to the bar',
    async (name) => {
      phone()
      const user = userEvent.setup()
      const { router } = renderShell('/home', rows())
      for (const close of [
        () => user.keyboard('{Escape}'),
        () => act(() => router.navigate(-1)),
        () => user.click(barItem(name)),
      ]) {
        await openPage(user, name)
        await close()
        await closed(name)
        expect(router.state.location.pathname).toBe('/home')
        await waitFor(() => expect(barItem(name)).toHaveFocus())
      }
    },
  )

  it('a held Escape or a double tap goes back once, not past the route', async () => {
    phone()
    const user = userEvent.setup()
    const { router } = renderShell('/usage', rows())
    await act(() => router.navigate('/home'))
    await openPage(user, 'Sessions')
    act(() => {
      for (let i = 0; i < 3; i += 1) fireEvent.keyDown(document.body, { key: 'Escape' })
    })
    await closed('Sessions')
    expect(router.state.location.pathname).toBe('/home')
  })

  it.each([
    ['the same item', ['Sessions', 'Sessions']],
    ['one item and then the other', ['Sessions', 'More']],
  ])('two taps before the first is drawn open one page: %s', async (_, names) => {
    phone()
    const { router } = renderShell('/usage', rows())
    await act(() => router.navigate('/home'))
    const items = names.map((name) => barItem(name))
    act(() => items.forEach((item) => fireEvent.click(item)))
    expect(await screen.findByRole('region', region('Sessions'))).toBeInTheDocument()
    await act(() => router.navigate(-1))
    await closed('Sessions')
    expect(screen.queryByRole('region', region('More'))).not.toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/home')
  })

  it.each<[string, Page | null, (root: HTMLElement | null) => Promise<HTMLElement>, string]>([
    ['Inbox in the bar', 'More', async () => barItem(/^Inbox/, 'link'), '/inbox'],
    ['New session in the bar', 'More', async () => barItem('New session'), '/new'],
    [
      'a page in More',
      'More',
      async (root) => within(root!).getByRole('link', { name: 'Usage' }),
      '/usage',
    ],
    [
      'View all',
      'Sessions',
      async (root) => within(root!).getByRole('link', { name: /^View all/ }),
      '/sessions',
    ],
    [
      'Manage agents',
      'Sessions',
      async (root) => {
        fireEvent.keyDown(within(root!).getByRole('button', { name: 'Filter by agent' }), {
          key: 'Enter',
        })
        return screen.findByRole('menuitem', { name: 'Manage agents' })
      },
      '/settings/agents',
    ],
  ])('after choosing %s, Back goes to where the user was', async (_, page, choice, path) => {
    phone()
    const user = userEvent.setup()
    const { router } = renderShell('/home', rows())
    const root = page && (await openPage(user, page))
    await user.click(await choice(root))
    await waitFor(() => expect(router.state.location.pathname).toBe(path))
    await closed(page!)
    await act(() => router.navigate(-1))
    expect(router.state.location.pathname).toBe('/home')
    expect(screen.queryByRole('region', region(page!))).not.toBeInTheDocument()
  })

  /** What the console's own shortcuts would hear: the chat stops its turn on Escape. */
  function below() {
    const heard = vi.fn()
    const onKeyDown = (e: KeyboardEvent) => e.key === 'Escape' && heard()
    document.addEventListener('keydown', onKeyDown)
    return { heard, stop: () => document.removeEventListener('keydown', onKeyDown) }
  }

  it.each(['before', 'after'])(
    'Escape closes the page and goes no further, whatever listens since %s it opened',
    async (when) => {
      phone()
      const user = userEvent.setup()
      const { router } = renderShell('/chat/main/webchat/a', rows())
      const early = when === 'before' ? below() : null
      // As after a reload: the page is there first, the chat comes later.
      await act(() => router.navigate('/chat/main/webchat/a', { state: { phonePage: 'sessions' } }))
      await screen.findByRole('region', region('Sessions'))
      const { heard, stop } = early ?? below()
      await user.keyboard('{Escape}')
      await closed('Sessions')
      expect(heard).not.toHaveBeenCalled()
      await user.keyboard('{Escape}')
      expect(heard).toHaveBeenCalledOnce()
      stop()
    },
  )

  it('one press of Escape closes one thing: what is held after that does nothing', async () => {
    phone()
    const user = userEvent.setup()
    renderShell('/home')
    const more = await openPage(user, 'More')
    const { heard, stop } = below()
    const held = () => fireEvent.keyDown(document.activeElement!, { key: 'Escape', repeat: true })
    // The press that closed a menu does not go on to the page.
    await user.click(await within(more).findByRole('button', { name: /^Status and account: / }))
    await user.keyboard('{Escape>}')
    await waitFor(() => expect(screen.queryByRole('menu')).not.toBeInTheDocument())
    held()
    await user.keyboard('{/Escape}')
    expect(more).toBeInTheDocument()
    // Nor does the one that closed the page go on to the chat.
    await user.keyboard('{Escape>}')
    await closed('More')
    held()
    held()
    expect(heard).not.toHaveBeenCalled()
    // A new press counts, even when the end of the last one went to another window.
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
    expect(heard).toHaveBeenCalledOnce()
    await user.keyboard('{/Escape}')
    stop()
  })

  it('Escape closes the page from its filter, but not while text is being composed', async () => {
    phone()
    const user = userEvent.setup()
    renderShell('/home')
    const list = await openPage(user, 'Sessions')
    const field = within(list).getByRole('searchbox', { name: 'Filter sessions' })
    await user.type(field, 'plan')
    fireEvent.keyDown(field, { key: 'Escape', isComposing: true })
    fireEvent.keyDown(field, { key: 'Escape', keyCode: 229 })
    await act(async () => {})
    expect(list).toBeInTheDocument()
    await user.keyboard('{Escape}')
    await closed('Sessions')
  })

  it('a page left open waits while the window is wide, and the main area can be used', async () => {
    const width = resizable()
    const user = userEvent.setup()
    renderShell('/home', rows())
    await openPage(user, 'More')
    width('wide')
    expect(await screen.findByTestId('list-pane')).toBeInTheDocument()
    expect(screen.queryByRole('region', region('More'))).not.toBeInTheDocument()
    expect(main()).not.toHaveAttribute('inert')
    // An Escape is the chat's again, which stops its turn on one.
    const { heard, stop } = below()
    await user.keyboard('{Escape}')
    expect(heard).toHaveBeenCalledOnce()
    stop()
    width('phone')
    expect(await screen.findByRole('region', region('More'))).toBeInTheDocument()
  })

  it('one takes the place of the other', async () => {
    phone()
    const user = userEvent.setup()
    const { router } = renderShell('/home', rows())
    await openPage(user, 'Sessions')
    await openPage(user, 'More')
    expect(screen.queryByRole('region', region('Sessions'))).not.toBeInTheDocument()
    await act(() => router.navigate(-1))
    await closed('More')
    expect(screen.queryByRole('region', region('Sessions'))).not.toBeInTheDocument()
  })

  it('Search in More opens the palette and gives the focus back to the bar', async () => {
    phone()
    const user = userEvent.setup()
    renderShell('/home')
    await user.click(within(await openPage(user, 'More')).getByRole('button', { name: 'Search' }))
    await screen.findByRole('dialog', { name: 'Command palette' })
    expect(screen.queryByRole('region', { name: 'More' })).not.toBeInTheDocument()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(barItem('More')).toHaveFocus()
  })

  it('Ctrl+B opens and closes Sessions', async () => {
    phone()
    const user = userEvent.setup()
    renderShell('/home')
    await user.keyboard('{Control>}b{/Control}')
    expect(await screen.findByRole('region', region('Sessions'))).toBeInTheDocument()
    await user.keyboard('{Control>}b{/Control}')
    await closed('Sessions')
  })

  it('Sessions opens on a rightward swipe from the left edge', async () => {
    phone()
    renderShell('/home')
    fireEvent.touchStart(document, { touches: [{ clientX: 5, clientY: 300 }] })
    fireEvent.touchMove(document, { touches: [{ clientX: 90, clientY: 305 }] })
    expect(await screen.findByRole('region', region('Sessions'))).toBeInTheDocument()
  })

  it('does not open under the chat’s workspace sheet', async () => {
    phone()
    const { router } = renderShell('/home')
    const sheet = document.createElement('aside')
    sheet.dataset.presentation = 'sheet'
    main().append(sheet)
    fireEvent.touchStart(sheet, { touches: [{ clientX: 5, clientY: 300 }] })
    fireEvent.touchMove(sheet, { touches: [{ clientX: 90, clientY: 305 }] })
    await act(async () => {})
    expect(router.state.location.state).toBeNull()
  })

  it('does not open behind a dialog', async () => {
    phone()
    const user = userEvent.setup()
    const { router } = renderShell('/home')
    await user.keyboard('{Control>}k{/Control}')
    await screen.findByRole('dialog', { name: 'Command palette' })
    // The dialog's scroll lock reads `changedTouches`.
    const at = (clientX: number) => {
      const touches = [{ clientX, clientY: 300 }]
      return { touches, changedTouches: touches }
    }
    fireEvent.touchStart(document, at(5))
    fireEvent.touchMove(document, at(90))
    await act(async () => {})
    expect(router.state.location.state).toBeNull()
  })

  it('stays closed while the user scrolls vertically', async () => {
    phone()
    const { router } = renderShell('/home')
    fireEvent.touchStart(document, { touches: [{ clientX: 10, clientY: 300 }] })
    fireEvent.touchMove(document, { touches: [{ clientX: 40, clientY: 420 }] })
    fireEvent.touchMove(document, { touches: [{ clientX: 120, clientY: 430 }] })
    await act(async () => {})
    expect(router.state.location.state).toBeNull()
    expect(screen.queryByRole('region', region('Sessions'))).not.toBeInTheDocument()
  })
})

describe('the page’s name on a phone', () => {
  it.each([
    ['/home', 'Home'],
    ['/new', 'New session'],
    ['/settings', 'Settings'],
  ])('%s, whose own heading says something else, gets it from the shell', async (path, name) => {
    phone()
    renderShell(path)
    await waitFor(() => expect(main().firstElementChild).toHaveTextContent(name))
    expect(main().firstElementChild).toHaveClass('phone-title')
  })

  it('a page that names itself is not named twice, nor any on a wide screen', async () => {
    phone()
    const { unmount } = renderShell('/usage')
    expect(await screen.findByRole('heading', { level: 1, name: 'Usage' })).toBeInTheDocument()
    expect(document.querySelector('.phone-title')).toBeNull()
    unmount()
    window.matchMedia = originalMatchMedia
    renderShell('/home')
    await screen.findByRole('navigation', { name: 'Main navigation' })
    expect(document.querySelector('.phone-title')).toBeNull()
  })
})

describe('the on-screen keyboard', () => {
  const innerHeight = window.innerHeight
  afterEach(() => {
    window.innerHeight = innerHeight
  })
  /** A visual viewport the test sizes, as a keyboard over the page does. */
  function viewport() {
    const vv = Object.assign(new EventTarget(), {
      height: window.innerHeight,
      offsetTop: 0,
      scale: 1,
    })
    vi.stubGlobal('visualViewport', vv)
    return (height: number, extra: { scale?: number; offsetTop?: number } = {}) =>
      act(() => {
        Object.assign(vv, { height, scale: 1, offsetTop: 0, ...extra })
        vv.dispatchEvent(new Event('resize'))
      })
  }
  /** The window itself gets another height, and the visual viewport with it. */
  const windowHeight = (resize: ReturnType<typeof viewport>, height: number) => {
    window.innerHeight = height
    resize(height)
  }
  const bar = () => document.querySelector<HTMLElement>('.phone-bar')!
  const shellHeight = () => document.documentElement.style.getPropertyValue('--shell-height')

  it('takes the bar away, gives the page what is left, and brings the bar back', async () => {
    phone()
    const resize = viewport()
    const full = window.innerHeight
    const user = userEvent.setup()
    renderShell('/home')
    const list = await openPage(user, 'Sessions')
    await user.click(within(list).getByRole('searchbox', { name: 'Filter sessions' }))
    // The focus alone is not a keyboard: a hardware one has none on the screen.
    expect(bar()).toBeVisible()
    resize(full - 300)
    expect(bar()).not.toBeVisible()
    expect(shellHeight()).toBe(`${full - 300}px`)
    resize(full)
    expect(bar()).toBeVisible()
    expect(shellHeight()).toBe('')
  })

  it('does not take a browser bar, a pinch or a smaller window for a keyboard', async () => {
    phone()
    const resize = viewport()
    const full = window.innerHeight
    const user = userEvent.setup()
    renderShell('/home')
    resize(full - 300)
    expect(bar()).toBeVisible()
    resize(full)
    const list = await openPage(user, 'Sessions')
    await user.click(within(list).getByRole('searchbox', { name: 'Filter sessions' }))
    resize(full - 80)
    expect(bar()).toBeVisible()
    resize(full / 2, { scale: 2 })
    expect(bar()).toBeVisible()
  })

  it('holds the layout still while a tap takes the focus out of the field', async () => {
    phone()
    const resize = viewport()
    const full = window.innerHeight
    const user = userEvent.setup()
    renderShell('/home')
    const list = await openPage(user, 'Sessions')
    const field = within(list).getByRole('searchbox', { name: 'Filter sessions' })
    await user.click(field)
    resize(full - 300)
    act(() => field.blur())
    expect(bar()).not.toBeVisible()
    // The keyboard is still on its way down: that is not the end of it.
    resize(full - 280)
    expect(bar()).not.toBeVisible()
    // And does not wait for a viewport that never grows back.
    await waitFor(() => expect(bar()).toBeVisible())
  })

  it('does not take a window made lower with the mouse for one, now or for the next field', async () => {
    phone()
    const resize = viewport()
    const full = window.innerHeight
    const user = userEvent.setup()
    renderShell('/home')
    const list = await openPage(user, 'Sessions')
    const field = within(list).getByRole('searchbox', { name: 'Filter sessions' })
    await user.click(field)
    windowHeight(resize, full - 250)
    expect(bar()).toBeVisible()
    act(() => field.blur())
    await user.click(field)
    expect(bar()).toBeVisible()
  })

  it('with a finger a lower window is one, until the field has lost the focus', async () => {
    stubMatchMedia((q) => q === PHONE_QUERY || q.includes('pointer: coarse'))
    const resize = viewport()
    const full = window.innerHeight
    const user = userEvent.setup()
    renderShell('/home')
    const list = await openPage(user, 'Sessions')
    const field = within(list).getByRole('searchbox', { name: 'Filter sessions' })
    await user.click(field)
    windowHeight(resize, full - 250)
    expect(bar()).not.toBeVisible()
    act(() => field.blur())
    await waitFor(() => expect(bar()).toBeVisible())
    // It stayed low without a field: then it is the window, for the next one too.
    await user.click(field)
    expect(bar()).toBeVisible()
    windowHeight(resize, full)
    windowHeight(resize, full - 250)
    expect(bar()).not.toBeVisible()
  })

  /** The filter of Sessions as a field at `top`, `height` px high, in a box of 400 that scrolls. */
  async function fieldInBox(top: number, height: number) {
    phone()
    const resize = viewport()
    const user = userEvent.setup()
    renderShell('/home')
    const list = await openPage(user, 'Sessions')
    const field = within(list).getByRole('searchbox', { name: 'Filter sessions' })
    const box = list.querySelector<HTMLElement>('.session-list')!
    box.style.overflowY = 'auto'
    vi.spyOn(box, 'scrollHeight', 'get').mockReturnValue(900)
    vi.spyOn(box, 'clientHeight', 'get').mockReturnValue(400)
    vi.spyOn(box, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 390, 400))
    vi.spyOn(field, 'getBoundingClientRect').mockImplementation(
      () => new DOMRect(0, top - box.scrollTop, 200, height),
    )
    await user.click(field)
    /** `y` px below its top. */
    const tap = (y: number, on: Element = field) =>
      fireEvent.click(on, { clientY: top - box.scrollTop + y })
    return { resize, box, field, tap, list, full: window.innerHeight }
  }
  const drawn = () => act(() => new Promise<void>((done) => requestAnimationFrame(() => done())))

  it('moves with the part that is seen, and brings the field into it', async () => {
    const { resize, box, full } = await fieldInBox(500, 40)
    resize(full - 300, { offsetTop: 90 })
    const root = document.documentElement.style
    expect(root.getPropertyValue('--shell-top')).toBe('90px')
    expect(root.getPropertyValue('--shell-bottom')).toBe('210px')
    // 540 is its foot, 388 the lowest it may have.
    await waitFor(() => expect(box.scrollTop).toBe(152))
    // Once: from then on the user scrolls, also while the page is panned.
    box.scrollTop = 40
    resize(full - 300, { offsetTop: 60 })
    await drawn()
    expect(box.scrollTop).toBe(40)
    // The keyboard got its bar of words: again.
    resize(full - 340)
    await drawn()
    expect(box.scrollTop).toBe(152)
  })

  // The box shows 0 to 400: what is brought in ends at 388, a line is 24 px either way.
  it.each([
    ['just fits: all of it, wherever the tap was', 376, 20, 288],
    ['does not fit, tapped high: nothing moves', 377, 20, 0],
    ['does not fit, tapped low: the tapped line comes in', 377, 200, 136],
  ])('a field that %s', async (_, height, y, scrolled) => {
    const { resize, box, tap, full } = await fieldInBox(300, height)
    tap(y)
    resize(full - 300)
    await drawn()
    expect(box.scrollTop).toBe(scrolled)
  })

  it('a high field keeps the tapped line in sight when the keyboard grows, until something is typed', async () => {
    const { resize, box, field, tap, full } = await fieldInBox(300, 600)
    tap(60)
    resize(full - 300)
    await drawn()
    expect(box.scrollTop).toBe(0)
    vi.spyOn(box, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 390, 360))
    resize(full - 340)
    await drawn()
    expect(box.scrollTop).toBe(36)
    fireEvent.input(field, { target: { value: 'x' } })
    box.scrollTop = 0
    resize(full - 300)
    await drawn()
    expect(box.scrollTop).toBe(0)
  })

  it.each<[string, (at: Awaited<ReturnType<typeof fieldInBox>>) => void, number]>([
    [
      'was scrolled inside itself since: the line where it is now',
      ({ field, tap }) => {
        tap(200)
        field.scrollTop = 80
      },
      56,
    ],
    [
      'was scrolled past the line: no further than its own edge',
      ({ field, tap }) => {
        tap(200)
        field.scrollTop = 500
      },
      0,
    ],
    [
      'was scrolled before the tap: the tapped line',
      ({ field, tap }) => {
        field.scrollTop = 80
        tap(200)
      },
      136,
    ],
    [
      'did not get the last tap: nothing moves',
      ({ list, tap }) => {
        tap(200)
        tap(200, list)
      },
      0,
    ],
  ])('a high field that %s', async (_, go, scrolled) => {
    const at = await fieldInBox(300, 600)
    go(at)
    at.resize(at.full - 300)
    await drawn()
    expect(at.box.scrollTop).toBe(scrolled)
  })

  it('a high field reached with the keyboard is left alone, whatever was tapped before', async () => {
    const { resize, box, tap, full } = await fieldInBox(300, 600)
    tap(200)
    const next = box.appendChild(document.createElement('textarea'))
    vi.spyOn(next, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 300, 200, 600))
    act(() => next.focus())
    resize(full - 300)
    await drawn()
    expect(box.scrollTop).toBe(0)
    next.remove()
  })

  it('is seen when a phone is turned upright with it open', async () => {
    const width = resizable()
    const resize = viewport()
    renderShell('/home')
    width('wide')
    const field = document.body.appendChild(document.createElement('textarea'))
    act(() => field.focus())
    resize(window.innerHeight - 300)
    width('phone')
    expect(bar()).not.toBeVisible()
    field.remove()
  })

  it('leaves nothing on the root when the window gets wide with the keyboard open', async () => {
    const width = resizable()
    const resize = viewport()
    const user = userEvent.setup()
    renderShell('/home')
    const list = await openPage(user, 'Sessions')
    await user.click(within(list).getByRole('searchbox', { name: 'Filter sessions' }))
    resize(window.innerHeight - 300)
    const names = ['--shell-height', '--shell-top', '--shell-bottom']
    const set = () => names.filter((n) => document.documentElement.style.getPropertyValue(n))
    expect(set()).toEqual(names)
    width('wide')
    expect(set()).toEqual([])
  })
})
