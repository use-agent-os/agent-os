type HelloSource = { on(event: string, handler: (...args: unknown[]) => void): () => void }

/**
 * Load a module on the first `_hello` and hand it to `ready` with that hello.
 * When the load fails (a redeploy while the tab is open, a network blip), the
 * next hello (a reconnect) tries again. Returns the unsubscribe.
 */
export function loadOnHello<M>(
  rpc: HelloSource,
  load: () => Promise<M>,
  ready: (module: M, hello: unknown) => void,
): () => void {
  let loading = false
  const off = rpc.on('_hello', (hello) => {
    if (loading) return
    loading = true
    load().then(
      (module) => {
        off()
        ready(module, hello)
      },
      () => {
        loading = false
      },
    )
  })
  return off
}
