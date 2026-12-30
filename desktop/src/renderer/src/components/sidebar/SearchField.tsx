import { Search, X } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { t } from '~/i18n'
import { useUi } from '~/stores/ui'

export function SearchField() {
  const query = useUi((s) => s.sessionQuery)
  const setQuery = useUi((s) => s.setSessionQuery)
  const focusPending = useUi((s) => s.searchFocusPending)
  const clearFocus = useUi((s) => s.clearSearchFocus)
  const inputRef = useRef<HTMLInputElement>(null)
  // ⇧⌘K: take the caret, once, even if the sidebar only just mounted.
  useEffect(() => {
    if (!focusPending) return
    inputRef.current?.focus()
    inputRef.current?.select()
    clearFocus()
  }, [focusPending, clearFocus])
  return (
    <label className="mac-search mx-2" data-clear="own">
      <Search className="size-3.5 shrink-0" strokeWidth={2} aria-hidden />
      <input
        ref={inputRef}
        type="search"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        placeholder={t('sidebar.search')}
        aria-label={t('sidebar.search')}
        spellCheck={false}
      />
      {query ? (
        <button type="button" aria-label={t('sidebar.search')} onClick={() => setQuery('')}>
          <X className="size-3.5" aria-hidden />
        </button>
      ) : null}
    </label>
  )
}
