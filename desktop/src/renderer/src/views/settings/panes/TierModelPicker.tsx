import { Check, Search } from 'lucide-react'
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import { useOverlayLayer } from '@/components/overlay-layer'
import { modelOptionLabel, type ModelOption } from '@/views/setup/logic'
import { t } from '~/i18n'
import { cn } from '~/lib/utils'
import { filterModelOptions } from './tier-model-filter'

/**
 * A tier's model dropdown with a search box on top. A native `<select>` cannot
 * hold a field, so this is a button and a listbox: typing narrows the list,
 * the arrows and Enter pick, Escape or a press outside closes.
 */
export function TierModelPicker({
  label,
  value,
  options,
  optionLabel,
  status,
  disabled,
  onChange,
}: {
  label: string
  value: string
  options: ModelOption[]
  optionLabel: (o: ModelOption) => string
  /** Loading / failed note shown when the list cannot be trusted yet. */
  status: string | null
  disabled: boolean
  onChange: (id: string) => void
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const [active, setActive] = useState(0)
  const root = useRef<HTMLDivElement>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const listId = useId()
  useOverlayLayer(open)

  // A saved model the catalog no longer lists stays selectable as itself.
  const all = useMemo(
    () =>
      value && !options.some((o) => o.id === value)
        ? [{ id: value, name: value }, ...options]
        : options,
    [options, value],
  )
  const shown = useMemo(() => filterModelOptions(all, query), [all, query])

  const close = (refocus: boolean) => {
    setOpen(false)
    setQuery('')
    if (refocus) trigger.current?.focus()
  }
  const choose = (id: string) => {
    if (id !== value) onChange(id)
    close(true)
  }

  useEffect(() => {
    if (!open) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      e.stopPropagation()
      close(true)
    }
    const onDown = (e: MouseEvent) => {
      if (!root.current?.contains(e.target as Node)) close(false)
    }
    document.addEventListener('keydown', onKey, true)
    document.addEventListener('mousedown', onDown, true)
    return () => {
      document.removeEventListener('keydown', onKey, true)
      document.removeEventListener('mousedown', onDown, true)
    }
  }, [open])

  return (
    <div className="stg-pick" ref={root}>
      <button
        ref={trigger}
        type="button"
        className="mac-select stg-pick__trigger"
        aria-label={label}
        aria-haspopup="listbox"
        aria-expanded={open}
        disabled={disabled}
        onClick={() => {
          setActive(
            Math.max(
              0,
              all.findIndex((o) => o.id === value),
            ),
          )
          setOpen((o) => !o)
        }}
      >
        {value || '—'}
      </button>
      {open ? (
        <div className="stg-pick__panel">
          <div className="stg-pick__search">
            <Search className="size-3.5" strokeWidth={1.75} aria-hidden />
            <input
              autoFocus
              value={query}
              placeholder={t('settings.router.tier.search')}
              aria-label={t('settings.router.tier.search')}
              role="combobox"
              aria-expanded
              aria-controls={listId}
              onChange={(e) => {
                setQuery(e.target.value)
                setActive(0)
              }}
              onKeyDown={(e) => {
                if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                  e.preventDefault()
                  const step = e.key === 'ArrowDown' ? 1 : -1
                  setActive((i) => Math.min(Math.max(i + step, 0), Math.max(shown.length - 1, 0)))
                } else if (e.key === 'Enter') {
                  e.preventDefault()
                  const row = shown[active]
                  if (row) choose(row.id)
                }
              }}
            />
          </div>
          <div id={listId} className="stg-pick__list" role="listbox" aria-label={label}>
            {shown.map((o, i) => (
              <button
                key={o.id}
                type="button"
                role="option"
                aria-selected={o.id === value}
                title={modelOptionLabel(o)}
                className={cn('stg-pick__opt', i === active && 'is-active')}
                onMouseEnter={() => setActive(i)}
                onClick={() => choose(o.id)}
              >
                <span className="stg-pick__check" aria-hidden>
                  {o.id === value ? <Check className="size-3" strokeWidth={2.5} /> : null}
                </span>
                {optionLabel(o)}
              </button>
            ))}
            {shown.length === 0 && query.trim() ? (
              <p className="stg-pick__empty">{t('settings.router.tier.searchEmpty')}</p>
            ) : null}
            {status ? <p className="stg-pick__empty">{status}</p> : null}
          </div>
        </div>
      ) : null}
    </div>
  )
}
