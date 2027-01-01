import { Loader2 } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { useRpc } from '@/app/providers'
import { getLocale, t } from '@/i18n'
import '@/i18n/en/webSetup'
import {
  forgetRemembered,
  listRemembered,
  type RememberedBrowser,
  type RememberedList,
} from '@/lib/operator-remember'
import { reauthenticate } from '@/lib/operator-proof'
import { Button } from '@/web/components/ui/button'
import { Row, Rows } from '@/web/motion/Rows'
import '@/web/styles/setup-proposal.css'
import { UnlockApprovalsButton, useUnlock } from './unlock'

function when(ms: number, options: Intl.DateTimeFormatOptions): string {
  return new Intl.DateTimeFormat(getLocale(), options).format(new Date(ms))
}

/**
 * The browsers the operator unlocked once and the gateway remembers: which one
 * is this, when each was last used, and a Forget for each. Forgetting this one
 * locks it again at once. Only a proved console can read the list.
 */
export function RememberedBrowsers() {
  const rpc = useRpc()
  const { state } = useUnlock()
  const [list, setList] = useState<RememberedList | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const proved = state === 'proved'

  const read = useCallback(
    () =>
      listRemembered(rpc).then(
        (next) => ({ next, failure: null as string | null }),
        (e: unknown) => ({
          next: null,
          failure: t('webSetup.rememberedLoadFailed', {
            message: e instanceof Error ? e.message : String(e),
          }),
        }),
      ),
    [rpc],
  )
  const load = useCallback(async () => {
    const { next, failure } = await read()
    if (next) setList(next)
    setError(failure)
  }, [read])

  useEffect(() => {
    if (!proved) return
    let live = true
    void read().then(({ next, failure }) => {
      if (!live) return
      if (next) setList(next)
      setError(failure)
    })
    return () => {
      live = false
    }
  }, [proved, read])

  const forget = async (browser: RememberedBrowser) => {
    setBusy(browser.id)
    setError(null)
    try {
      await forgetRemembered(rpc, browser)
      if (browser.current) reauthenticate(rpc)
      else await load()
    } catch (e) {
      setError(t('webSetup.forgetFailed', { message: e instanceof Error ? e.message : String(e) }))
    } finally {
      setBusy(null)
    }
  }

  if (!proved) {
    return (
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <p className="text-small text-text-muted">{t('webSetup.rememberedUnavailable')}</p>
        {state === 'unknown' ? null : <UnlockApprovalsButton />}
      </div>
    )
  }
  if (!list) {
    return error ? (
      <p role="alert" className="sp-error">
        {error}
      </p>
    ) : (
      <Loader2 aria-hidden className="size-4 animate-spin text-text-muted" />
    )
  }
  return (
    <div className="sp-remembered">
      <p className="text-small text-text-muted">
        {t('webSetup.rememberedHint', { days: list.lifetimeDays })}
      </p>
      {list.sessions.length === 0 ? (
        <p className="text-small">{t('webSetup.rememberedNone')}</p>
      ) : (
        <ul role="list" className="sp-remembered-list">
          <Rows>
            {list.sessions.map((b) => (
              <Row key={b.id}>
                <div className="sp-remembered-one" data-current={b.current || undefined}>
                  <div className="min-w-0 flex-1">
                    <p className="font-medium">
                      {b.label}
                      {b.current ? (
                        <span className="sp-this"> · {t('webSetup.rememberedThis')}</span>
                      ) : null}
                    </p>
                    <p className="text-small text-text-muted">
                      {t('webSetup.rememberedLastUsed', {
                        time: when(b.lastUsedAt, { dateStyle: 'medium', timeStyle: 'short' }),
                      })}
                      {' · '}
                      {t('webSetup.rememberedExpires', {
                        date: when(b.expiresAt, { dateStyle: 'medium' }),
                      })}
                    </p>
                  </div>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy !== null}
                    onClick={() => void forget(b)}
                  >
                    {busy === b.id ? t('webSetup.forgetting') : t('webSetup.forget')}
                  </Button>
                </div>
              </Row>
            ))}
          </Rows>
        </ul>
      )}
      {error ? (
        <p role="alert" className="sp-error">
          {error}
        </p>
      ) : null}
    </div>
  )
}
