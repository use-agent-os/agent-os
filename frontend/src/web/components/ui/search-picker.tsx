import * as PopoverPrimitive from '@radix-ui/react-popover'
import { Check, Search } from 'lucide-react'
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { cn } from '@/lib/utils'
import { Input } from './input'
import { menuContentClass, menuItemClass, menuLabelClass, menuSeparatorClass } from './menu-styles'
import { OverlayLayer } from './overlay-layer'

export interface PickerOption {
  value: string
  label: string
  /** More text the search matches, e.g. the id behind a display name. */
  keywords?: string
  title?: string
}

export interface PickerGroup {
  id: string
  /** A heading above the options; left out for a lone leading choice. */
  label?: string
  options: readonly PickerOption[]
}

/** Case-insensitive substring search; a group with no match is left out. */
function filterGroups(groups: readonly PickerGroup[], query: string): PickerGroup[] {
  const needle = query.trim().toLowerCase()
  return groups
    .map((group) => ({
      ...group,
      options: needle
        ? group.options.filter((o) =>
            [o.label, o.keywords].some((text) => text?.toLowerCase().includes(needle)),
          )
        : group.options,
    }))
    .filter((group) => group.options.length > 0)
}

interface SearchPickerProps {
  /** Names the list; the trigger carries its own name. */
  label: string
  /** The value of the chosen option. */
  value: string
  groups: readonly PickerGroup[]
  onSelect(value: string): void
  searchLabel: string
  emptyLabel: string
  /** Offers the typed text itself when no option has exactly that value. */
  customLabel?(query: string): string
  /** Below the list: loading / failed state, a reload action. */
  footer?: ReactNode
  onOpenChange?(open: boolean): void
  /** The button that opens the list. */
  children: ReactNode
  className?: string
  itemClassName?: string
}

/**
 * A button that opens a list with a search field on top. Focus stays in the
 * field: typing narrows the list, the arrows and Enter pick, Escape or a press
 * outside closes. For lists too long for a menu or a native <select>.
 */
export function SearchPicker({ children, onOpenChange, className, ...list }: SearchPickerProps) {
  const [open, setOpen] = useState(false)
  const content = useRef<HTMLDivElement>(null)
  const change = (next: boolean) => {
    setOpen(next)
    onOpenChange?.(next)
  }
  return (
    <PopoverPrimitive.Root open={open} onOpenChange={change}>
      <PopoverPrimitive.Trigger asChild>{children}</PopoverPrimitive.Trigger>
      <PopoverPrimitive.Portal>
        <PopoverPrimitive.Content
          ref={content}
          align="start"
          sideOffset={4}
          collisionPadding={8}
          aria-label={list.label}
          className={cn(
            menuContentClass,
            'flex max-h-[min(24rem,var(--radix-popover-content-available-height,24rem))] max-w-[calc(100vw-1rem)] flex-col outline-none',
            className,
          )}
          onOpenAutoFocus={(e) => {
            // On a phone, focusing the field would cover the list with the keyboard.
            if (!window.matchMedia?.('(pointer: coarse)').matches) return
            e.preventDefault()
            content.current?.focus()
          }}
        >
          <OverlayLayer />
          <PickerList {...list} close={() => change(false)} />
        </PopoverPrimitive.Content>
      </PopoverPrimitive.Portal>
    </PopoverPrimitive.Root>
  )
}

/** Mounted while open only, so every opening starts with an empty search. */
function PickerList({
  label,
  value,
  groups,
  onSelect,
  searchLabel,
  emptyLabel,
  customLabel,
  footer,
  itemClassName,
  close,
}: Omit<SearchPickerProps, 'children' | 'onOpenChange' | 'className'> & { close(): void }) {
  const id = useId()
  const listRef = useRef<HTMLDivElement>(null)
  const [query, setQuery] = useState('')
  // Tracked by key, not index: the list can grow while it is open.
  const [activeKey, setActiveKey] = useState<string | null>(null)

  const typed = query.trim()
  const shown = filterGroups(groups, query)
  if (customLabel && typed && !groups.some((g) => g.options.some((o) => o.value === typed))) {
    shown.push({ id: 'custom', options: [{ value: typed, label: customLabel(typed) }] })
  }
  const keyOf = (group: PickerGroup, option: PickerOption) => `${group.id}:${option.value}`
  const rows = shown.flatMap((g) => g.options.map((o) => ({ key: keyOf(g, o), value: o.value })))
  const at = rows.findIndex((r) => r.key === activeKey)
  const selected = typed ? -1 : rows.findIndex((r) => r.value === value)
  const active = at >= 0 ? at : Math.max(selected, 0)
  const current = rows[active]?.key
  const indexOf = new Map(rows.map((r, i) => [r.key, i]))
  const rowId = (key: string) => `${id}-${indexOf.get(key)}`

  useEffect(() => {
    listRef.current?.querySelector('[data-active]')?.scrollIntoView({ block: 'nearest' })
  }, [current])

  const choose = (next: string) => {
    onSelect(next)
    close()
  }

  return (
    <>
      <Input
        type="search"
        size="sm"
        icon={<Search />}
        wrapperClassName="mb-1 shrink-0"
        autoComplete="off"
        spellCheck={false}
        role="combobox"
        aria-expanded
        aria-autocomplete="list"
        aria-controls={`${id}-list`}
        aria-activedescendant={current ? rowId(current) : undefined}
        aria-label={searchLabel}
        placeholder={searchLabel}
        value={query}
        onChange={(e) => {
          setQuery(e.target.value)
          setActiveKey(null)
        }}
        onKeyDown={(e) => {
          // An Enter that confirms an input-method composition picks nothing.
          if (e.nativeEvent.isComposing) return
          if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault()
            const next = active + (e.key === 'ArrowDown' ? 1 : -1)
            setActiveKey(rows[Math.min(Math.max(next, 0), rows.length - 1)]?.key ?? null)
          } else if (e.key === 'Enter') {
            e.preventDefault()
            const row = rows[active]
            if (row) choose(row.value)
          }
        }}
      />
      <div
        ref={listRef}
        id={`${id}-list`}
        role="listbox"
        aria-label={label}
        className="min-h-0 flex-1 overflow-y-auto overscroll-contain"
      >
        {shown.map((group, g) => (
          <div
            key={group.id}
            role="group"
            aria-labelledby={group.label ? `${id}-g-${group.id}` : undefined}
          >
            {g > 0 ? <div aria-hidden className={cn(menuSeparatorClass, 'mx-0')} /> : null}
            {group.label ? (
              <div id={`${id}-g-${group.id}`} className={menuLabelClass}>
                {group.label}
              </div>
            ) : null}
            {group.options.map((option) => {
              const key = keyOf(group, option)
              const chosen = option.value === value
              return (
                <div
                  key={key}
                  id={rowId(key)}
                  role="option"
                  aria-selected={chosen}
                  data-active={key === current || undefined}
                  title={option.title}
                  className={cn(
                    menuItemClass,
                    'cursor-pointer pr-8 data-[active]:bg-accent-tint data-[active]:shadow-[inset_3px_0_0_var(--ring)]',
                    itemClassName,
                  )}
                  onMouseMove={() => {
                    if (key !== current) setActiveKey(key)
                  }}
                  // Keep focus (and the arrow keys) in the search field.
                  onMouseDown={(e) => e.preventDefault()}
                  onClick={() => choose(option.value)}
                >
                  <span className="min-w-0 break-words">{option.label}</span>
                  {chosen ? <Check className="absolute right-2 text-accent!" aria-hidden /> : null}
                </div>
              )
            })}
          </div>
        ))}
      </div>
      {rows.length === 0 ? (
        <p role="status" className="px-2.5 py-2 text-small text-text-muted">
          {emptyLabel}
        </p>
      ) : null}
      {footer}
    </>
  )
}
