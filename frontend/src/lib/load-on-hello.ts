type HelloSource = { on(event: string, handler: (...args: unknown[]) => void): () => void }

/**
 * Load a module on the first `_hello` and hand it to `ready` with that hello.
 * When the load fails (a redeploy while the tab is open, a network blip), the
 * next hello (a reconnect) tries again, and `failed` is handed a way to try
 * before that. Returns the unsubscribe.
 */
export function loadOnHello<M>(
  rpc: HelloSource,
  load: () => Promise<M>,
  ready: (module: M, hello: unknown) => void,
  failed?: (retry: () => void) => void,
): () => void {
  let loading = false
  let done = false
  const attempt = (hello: unknown) => {
    if (loading || done) return
    loading = true
    load().then(
      (module) => {
        stop()
        ready(module, hello)
      },
      () => {
        loading = false
        if (!done) failed?.(() => attempt(hello))
      },
    )
  }
  const off = rpc.on('_hello', attempt)
  const stop = () => {
    done = true
    off()
  }
  return stop
}
