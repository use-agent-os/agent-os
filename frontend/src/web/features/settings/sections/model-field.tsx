import { ChevronDown, Loader2, RefreshCw } from 'lucide-react'
import { useMemo } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webSetConfig'
import { cn } from '@/lib/utils'
import { modelOptionLabel, type ModelOption } from '@/views/setup/logic'
import { Button } from '@/web/components/ui/button'
import { fieldVariants } from '@/web/components/ui/input'
import { SearchPicker, type PickerGroup } from '@/web/components/ui/search-picker'
import type { ProviderModels } from './provider-models'

/** The id the config holds, plus the context window when known. */
function optionLabel(option: ModelOption): string {
  const ctx = Number(option.contextWindow || 0)
  return ctx > 0 ? `${option.id} · ${Math.round(ctx / 1000)}k` : option.id
}

/**
 * A model id, picked from the provider's models through a search field. An id
 * the list does not know can still be typed and used.
 */
export function ModelField({
  id,
  label,
  describedBy,
  value,
  models,
  options = models.options,
  emptyLabel,
  onReload = () => models.reload(),
  onChange,
}: {
  id?: string
  label: string
  describedBy?: string
  value: string
  models: ProviderModels
  /** Narrows or reorders the provider's models (image tier, judge). */
  options?: readonly ModelOption[]
  /** When set, a leading choice that clears the value. */
  emptyLabel?: string
  onReload?(): void
  onChange(value: string): void
}) {
  const groups = useMemo<PickerGroup[]>(() => {
    const out: PickerGroup[] = []
    if (emptyLabel) out.push({ id: 'empty', options: [{ value: '', label: emptyLabel }] })
    // A saved model the list does not name stays selectable as itself.
    if (value && !options.some((o) => o.id === value)) {
      out.push({ id: 'current', options: [{ value, label: value }] })
    }
    out.push({
      id: 'models',
      label: t('webSetConfig.models'),
      options: options.map((o) => ({
        value: o.id,
        label: optionLabel(o),
        keywords: o.name,
        title: modelOptionLabel(o),
      })),
    })
    return out
  }, [options, value, emptyLabel])

  const status = models.loading
    ? t('webSetConfig.modelsLoading')
    : models.error
      ? t('webSetConfig.modelsFailed', { message: models.error })
      : t('webSetConfig.modelsCount', { count: String(options.length) })

  return (
    <SearchPicker
      label={label}
      value={value}
      groups={groups}
      onSelect={onChange}
      searchLabel={t('webSetConfig.modelSearch')}
      emptyLabel={t('webSetConfig.modelSearchEmpty')}
      customLabel={(query) => t('webSetConfig.modelUseTyped', { model: query })}
      className="w-[max(18rem,var(--radix-popover-trigger-width))]"
      itemClassName="font-mono text-small"
      footer={
        <div className="mt-1 flex shrink-0 items-center gap-2 border-t border-border pt-1 pl-2.5 text-small text-text-muted">
          <span role="status" title={status} className="line-clamp-2 min-w-0 flex-1 break-words">
            {status}
          </span>
          <Button size="sm" variant="ghost" disabled={models.loading} onClick={onReload}>
            {models.loading ? <Loader2 className="animate-spin" /> : <RefreshCw />}
            {t('webSetConfig.modelsReload')}
          </Button>
        </div>
      }
    >
      <button
        type="button"
        id={id}
        role="combobox"
        aria-label={label}
        aria-describedby={describedBy}
        title={value || undefined}
        className={cn(
          fieldVariants(),
          'flex cursor-pointer items-center justify-between gap-2 text-left shadow-inset',
        )}
      >
        <span className={cn('truncate', value ? 'font-mono text-small' : 'text-text-muted')}>
          {value || emptyLabel || t('webSetConfig.modelChoose')}
        </span>
        <ChevronDown className="size-4 shrink-0 text-text-muted" aria-hidden />
      </button>
    </SearchPicker>
  )
}
