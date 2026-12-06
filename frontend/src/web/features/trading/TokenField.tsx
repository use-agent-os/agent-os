import { useQuery } from '@tanstack/react-query'
import { useState } from 'react'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webTrading'
import { useConnection } from '@/stores/connection'
import { errorText, sameAddress, shortAddress } from '@/views/trading/logic'
import type { SearchToken, Token } from '@/views/trading/types'
import { Button } from '@/web/components/ui/button'
import { Input } from '@/web/components/ui/input'
import { clampSym, clampText } from './safety'
import { useDebounced } from './ticket'
import { ask } from './writes'

// A token found by symbol, name or address on one network, for a ticket of a
// paired browser. Once picked its address is shown whole: a symbol is
// anyone's to mint, the address is the token.

/** Characters of a search before the engine is asked. */
const SEARCH_MIN = 2
const SEARCH_MAX = 8

function useTokenSearch(chainId: number | null, query: string) {
  const rpc = useRpc()
  const connected = useConnection((s) => s.state === 'connected')
  const debounced = useDebounced(query.trim())
  const result = useQuery<{ tokens?: SearchToken[] }>({
    queryKey: ['web-trading-tokens', chainId, debounced.toLowerCase()],
    enabled: connected && chainId !== null && debounced.length >= SEARCH_MIN,
    queryFn: () => ask(rpc, 'trading.tokens.search', { chainId, query: debounced }),
    staleTime: 30_000,
    retry: false,
  })
  return { ...result, debounced }
}

export function TokenField({
  id,
  label,
  chainId,
  value,
  onChange,
  exclude,
  testId,
}: {
  id: string
  label: string
  chainId: number
  value: Token | null
  onChange: (token: Token | null) => void
  /** An address never offered (what a swap already sells). */
  exclude?: string
  testId?: string
}) {
  const [search, setSearch] = useState('')
  const found = useTokenSearch(value ? null : chainId, search)
  const hits = (found.data?.tokens ?? [])
    .filter((token) => !exclude || !sameAddress(token.address, exclude))
    .slice(0, SEARCH_MAX)
  return (
    <div className="flex flex-col gap-1">
      <label className="trd-note" htmlFor={id}>
        {label}
      </label>
      {value ? (
        <div className="flex items-center justify-between gap-2" data-testid={testId}>
          <span className="min-w-0">
            <span className="font-medium">{clampSym(value.symbol)}</span>{' '}
            <span className="trd-note">{clampText(value.name, 32)}</span>
            {value.verified ? null : (
              <span className="trd-note"> · {t('webTrading.swapUnverified')}</span>
            )}
            {/* Whole: the ends of an address are what a look-alike copies. */}
            <span className="trd-mono trd-note block break-all">{value.address}</span>
          </span>
          <Button type="button" variant="outline" size="sm" onClick={() => onChange(null)}>
            {t('webTrading.swapChange')}
          </Button>
        </div>
      ) : (
        <>
          <Input
            id={id}
            autoComplete="off"
            spellCheck={false}
            placeholder={t('webTrading.swapSearch')}
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          {found.debounced.length >= SEARCH_MIN ? (
            found.isPending ? (
              <p className="trd-note">{t('webTrading.swapSearching')}</p>
            ) : found.isError ? (
              <p role="alert" className="text-small text-danger">
                {errorText(found.error)}
              </p>
            ) : hits.length === 0 ? (
              <p className="trd-note">{t('webTrading.swapNoToken')}</p>
            ) : (
              <ul className="flex flex-col gap-1" aria-label={t('webTrading.swapResults')}>
                {hits.map((token) => (
                  <li key={token.address}>
                    <Button
                      type="button"
                      variant="ghost"
                      className="h-auto w-full justify-between gap-3 py-1.5 text-left"
                      onClick={() => {
                        onChange(token)
                        setSearch('')
                      }}
                    >
                      <span className="min-w-0">
                        <span className="font-medium">{clampSym(token.symbol)}</span>{' '}
                        <span className="trd-note">{clampText(token.name, 24)}</span>
                        {token.verified ? null : (
                          <span className="trd-note"> · {t('webTrading.swapUnverified')}</span>
                        )}
                      </span>
                      <span className="trd-mono trd-note">{shortAddress(token.address)}</span>
                    </Button>
                  </li>
                ))}
              </ul>
            )
          ) : null}
        </>
      )}
    </div>
  )
}
