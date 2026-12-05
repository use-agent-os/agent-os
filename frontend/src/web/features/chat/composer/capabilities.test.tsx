import '@/test/web'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ELEVATED_MODE_KEY, setBrowserPermissionChoice } from '@/services/approval-monitor'
import { FakeRpc } from '@/test/fake-rpc'
import { testQueryClient, WebTestProviders } from '@/test/render-web'
import { usePermissionMode, useUnpinnedRoute } from './capabilities'

function unpinnedLabel(config: Record<string, unknown>) {
  const rpc = new FakeRpc().handle('config.get', config)
  const queryClient = testQueryClient()
  const wrapper = ({ children }: { children: ReactNode }) => (
    <WebTestProviders rpc={rpc} queryClient={queryClient}>
      {children}
    </WebTestProviders>
  )
  return renderHook(() => useUnpinnedRoute(), { wrapper })
}

describe('useUnpinnedRoute', () => {
  it('names the Pilot Router when it is on', async () => {
    const { result } = unpinnedLabel({
      agentos_router: { enabled: true },
      llm: { model: 'base-model' },
    })
    await waitFor(() => expect(result.current).toBe('Auto (Pilot Router)'))
  })

  it('names the configured model when the router is off', async () => {
    const { result } = unpinnedLabel({
      agentos_router: { enabled: false },
      llm: { model: 'base-model' },
    })
    await waitFor(() => expect(result.current).toBe('Default · base-model'))
  })

  it('says "Default model" when the router is off and no model is set', async () => {
    const { result } = unpinnedLabel({ agentos_router: { enabled: false } })
    await waitFor(() => expect(result.current).toBe('Default model'))
  })
})

describe('usePermissionMode', () => {
  const SESSION = 'agent:main:webchat:a'

  afterEach(() => {
    setBrowserPermissionChoice('default')
    vi.unstubAllGlobals()
  })

  function permissionMode(config: Record<string, unknown>) {
    const rpc = new FakeRpc().handle('config.get', config)
    const queryClient = testQueryClient()
    const wrapper = ({ children }: { children: ReactNode }) => (
      <WebTestProviders rpc={rpc} queryClient={queryClient}>
        {children}
      </WebTestProviders>
    )
    return renderHook(() => usePermissionMode(SESSION), { wrapper })
  }

  function stubFetch(body: unknown, status = 200) {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(body), { status }))
    vi.stubGlobal('fetch', fetchMock)
    return fetchMock
  }

  it('follows permissions.mode until a choice is made here', async () => {
    const { result } = permissionMode({ permissions: { mode: 'ask' } })
    await waitFor(() => expect(result.current.inherited).toBe('ask'))
    expect(result.current.choice).toBe('default')
    expect(result.current.effective).toBe('ask')
  })

  it('reads an older config: no mode and default_mode "bypass" is Auto', async () => {
    const { result } = permissionMode({ permissions: { mode: null, default_mode: 'bypass' } })
    await waitFor(() => expect(result.current.inherited).toBe('auto'))
  })

  it('sends the choice as permissionMode and never as a legacy mode token', async () => {
    const fetchMock = stubFetch({ mode: 'full', permissionMode: 'bypass', resolvedPending: 0 })
    const { result } = permissionMode({ permissions: { mode: 'auto' } })
    await act(() => result.current.set('bypass'))
    const [url, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit]
    expect(url).toContain('/api/elevated-mode')
    expect(JSON.parse(String(init.body))).toEqual({ sessionKey: SESSION, permissionMode: 'bypass' })
    expect(result.current.choice).toBe('bypass')
    expect(result.current.effective).toBe('bypass')

    await act(() => result.current.set('default'))
    const [, cleared] = fetchMock.mock.calls[1] as unknown as [string, RequestInit]
    expect(JSON.parse(String(cleared.body))).toEqual({
      sessionKey: SESSION,
      permissionMode: 'default',
    })
    expect(result.current.choice).toBe('default')
    expect(localStorage.getItem(ELEVATED_MODE_KEY)).toBeNull()
  })

  it('a refused connection (403) clears the choice and disables the control', async () => {
    stubFetch({ error: 'control connection required' }, 403)
    const { result } = permissionMode({ permissions: { mode: 'auto' } })
    await act(() => result.current.set('ask'))
    expect(result.current.choice).toBe('default')
    expect(result.current.unavailable).toBe(true)
  })

  it('a paired browser refused a mode above the gateway keeps the control and its choice', async () => {
    stubFetch({ permissionMode: 'ask' })
    const { result } = permissionMode({ permissions: { mode: 'auto' } })
    await act(() => result.current.set('ask'))
    stubFetch({ error: 'needs a signature', code: 'device.signature_required' }, 403)
    await act(() => result.current.set('bypass'))
    expect(result.current.choice).toBe('ask')
    expect(result.current.unavailable).toBe(false)
  })

  it('keeps the previous choice when the gateway does not take the new one', async () => {
    stubFetch({ error: 'boom' }, 500)
    const { result } = permissionMode({ permissions: { mode: 'auto' } })
    await act(() => result.current.set('bypass'))
    expect(result.current.choice).toBe('default')
  })
})
