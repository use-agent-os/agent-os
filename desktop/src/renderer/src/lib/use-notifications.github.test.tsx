// Where a click about a GitHub ticket lands: from a notification of macOS, from a banner
// or the bell, and from the menu bar's row.
import { act, renderHook } from '@testing-library/react'
import { useEffect, type ReactNode } from 'react'
import { MemoryRouter, useLocation } from 'react-router'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type { NotifyTarget } from '@shared/notify'
import { NO_TICKETS, useWaitingTickets } from '@/lib/waiting-tickets'
import { FakeRpc } from '@/test/fake-rpc'
import { ticket } from '@/test/github-work'
import { providersFor } from '@/test/providers'
import { useUi } from '~/stores/ui'
import { activateTarget } from './notifications/dispatch'
import { useGitHubNeeds } from './github-needs'
import { useNotificationSignals } from './use-notifications'

const clicks: { native?: (target: NotifyTarget) => void; tray?: (target: NotifyTarget) => void } =
  {}
const at = { path: '' }
function Where() {
  const { pathname, search } = useLocation()
  useEffect(() => {
    at.path = `${pathname}${search}`
  }, [pathname, search])
  return null
}

beforeEach(() => {
  Object.assign(window, {
    agentos: {
      notify: {
        badge: async () => {},
        onActivated: (go: (target: NotifyTarget) => void) => {
          clicks.native = go
          return () => {}
        },
      },
      tray: {
        onNavigate: (go: (target: NotifyTarget) => void) => {
          clicks.tray = go
          return () => {}
        },
      },
    },
  })
  const { wrapper: Providers } = providersFor(new FakeRpc())
  renderHook(() => useNotificationSignals(), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <Providers>
        <MemoryRouter initialEntries={['/sessions']}>
          {children}
          <Where />
        </MemoryRouter>
      </Providers>
    ),
  })
})
afterEach(() => {
  delete (window as { agentos?: unknown }).agentos
  useWaitingTickets.setState(NO_TICKETS)
  useGitHubNeeds.setState({ changes: false })
})

const waits = (number: number) =>
  ticket(number, { stage: 'needs_you', change: { attempt: 1, state: 'ready' } })

describe('a click', () => {
  it.each([
    ['of macOS', () => clicks.native!],
    ['in the app', () => activateTarget],
  ])('on a notification %s opens its ticket, or its change, with no sheet over it', (_n, click) => {
    act(() => useUi.getState().openSettings('gateway'))
    act(() => click()({ type: 'github', ticket: 't/7' }))
    expect(at.path).toBe('/github?ticket=t%2F7')
    expect(useUi.getState().settingsOpen).toBe(false)
    act(() => click()({ type: 'github', ticket: 't7', review: true }))
    expect(at.path).toBe('/github?ticket=t7&review=t7')
  })

  it('on a notification about several opens the page, whichever ticket waits now', () => {
    useGitHubNeeds.setState({ changes: true })
    useWaitingTickets.setState({ tickets: [waits(7)], more: false })
    for (const click of [clicks.native!, activateTarget]) {
      act(() => click({ type: 'github' }))
      expect(at.path).toBe('/github')
    }
  })

  it("on the menu bar's row opens the page, or the one ticket that waits", () => {
    useWaitingTickets.setState({ tickets: [waits(7), waits(8)], more: false })
    act(() => clicks.tray!({ type: 'github' }))
    expect(at.path).toBe('/github')
    useWaitingTickets.setState({ tickets: [waits(7)], more: true })
    act(() => clicks.tray!({ type: 'github' }))
    expect(at.path).toBe('/github')
    useWaitingTickets.setState({ tickets: [waits(7)], more: false })
    act(() => clicks.tray!({ type: 'github' }))
    expect(at.path).toBe('/github?ticket=t7')
    useGitHubNeeds.setState({ changes: true })
    act(() => clicks.tray!({ type: 'github' }))
    expect(at.path).toBe('/github?ticket=t7&review=t7')
  })
})
