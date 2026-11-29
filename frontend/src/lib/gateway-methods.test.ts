import { act, renderHook } from '@testing-library/react'
import { createElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { RpcContext } from '@/app/providers'
import { FakeRpc } from '@/test/fake-rpc'
import {
  BROWSER_TOOL_METHODS,
  CONNECTION_GRACE_MS,
  FILES_TOOL_METHODS,
  toolAvailable,
  useGatewayConnected,
} from './gateway-methods'
import { REQUIRED_METHODS } from './required-methods'

describe('tool method gating', () => {
  it('offers a tool when the gateway lists its methods, or lists none', () => {
    const files = { methods: FILES_TOOL_METHODS }
    const browser = { methods: BROWSER_TOOL_METHODS }
    expect(toolAvailable(files, null)).toBe(true)
    expect(toolAvailable(files, ['workspace.files.list', 'workspace.files.read'])).toBe(true)
    expect(toolAvailable(files, ['workspace.files.list'])).toBe(false)
    expect(toolAvailable(browser, ['workspace.files.list', 'workspace.files.read'])).toBe(false)
    expect(toolAvailable(browser, ['browser.status', 'browser.snapshot', 'health'])).toBe(true)
  })

  it('names only methods the console lists as required', () => {
    for (const method of [...FILES_TOOL_METHODS, ...BROWSER_TOOL_METHODS]) {
      expect(REQUIRED_METHODS).toContain(method)
    }
  })
})

describe('useGatewayConnected', () => {
  beforeEach(() => vi.useFakeTimers())
  afterEach(() => vi.useRealTimers())

  function setup(rpc: FakeRpc) {
    const wrapper = ({ children }: { children: ReactNode }) =>
      createElement(RpcContext.Provider, { value: rpc.asClient() }, children)
    return renderHook(() => useGatewayConnected(), { wrapper })
  }

  it('follows the connection, after a grace period for a short drop', () => {
    const rpc = new FakeRpc()
    const { result } = setup(rpc)
    expect(result.current).toBe(true)
    act(() => rpc.setState('disconnected'))
    // A reconnect inside the grace period never shows as offline.
    expect(result.current).toBe(true)
    act(() => {
      vi.advanceTimersByTime(CONNECTION_GRACE_MS - 100)
      rpc.setState('connecting')
    })
    expect(result.current).toBe(true)
    act(() => rpc.setState('connected'))
    act(() => {
      vi.advanceTimersByTime(CONNECTION_GRACE_MS)
    })
    expect(result.current).toBe(true)

    // Down for longer than that: offline, through every reconnect attempt.
    act(() => rpc.setState('disconnected'))
    act(() => {
      vi.advanceTimersByTime(CONNECTION_GRACE_MS / 2)
      rpc.setState('connecting')
      vi.advanceTimersByTime(CONNECTION_GRACE_MS / 2)
    })
    expect(result.current).toBe(false)
    act(() => rpc.setState('connected'))
    expect(result.current).toBe(true)
  })

  it('starts the grace period when it mounts on a connection that is down', () => {
    const rpc = new FakeRpc()
    rpc.state = 'connecting'
    const { result } = setup(rpc)
    expect(result.current).toBe(true)
    act(() => {
      vi.advanceTimersByTime(CONNECTION_GRACE_MS)
    })
    expect(result.current).toBe(false)
  })

  it('takes a client that reports no state as connected', () => {
    const rpc = new FakeRpc()
    ;(rpc as { state?: unknown }).state = undefined
    const { result } = setup(rpc)
    act(() => {
      vi.advanceTimersByTime(CONNECTION_GRACE_MS * 2)
    })
    expect(result.current).toBe(true)
  })
})
