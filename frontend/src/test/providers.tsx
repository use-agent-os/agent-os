// The two contexts the shared hooks read, and nothing of either app around them.
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { RpcContext } from '@/app/providers'
import type { FakeRpc } from './fake-rpc'

/** A `wrapper` for `renderHook` and `render`, with the query client that it holds. */
export function providersFor(rpc: FakeRpc) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 }, mutations: { retry: false } },
  })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <RpcContext.Provider value={rpc.asClient()}>
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    </RpcContext.Provider>
  )
  return { queryClient, wrapper }
}
