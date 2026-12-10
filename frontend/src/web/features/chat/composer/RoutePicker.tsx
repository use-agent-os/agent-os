import { Route } from 'lucide-react'
import { useMemo } from 'react'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webChat'
import type { WsRpcClient } from '@/lib/ws-rpc'
import { useRoutePin, type RoutePinApi } from '@/views/chat/useRoutePin'
import { SearchPicker, type PickerGroup } from '@/web/components/ui/search-picker'
import { useUnpinnedRoute } from './capabilities'
import { newSessionProbeKey } from './NewSessionUnlock'
import { ToolbarChip } from './parts'

/** A route as the picker's value: `auto`, `tier:<tier>` or `model:<id>`. */
export type RouteChoice = string

export const AUTO_ROUTE: RouteChoice = 'auto'

const TIER = 'tier:'
const MODEL = 'model:'

/** Put a route chosen before the session existed on that session. */
export async function applyRoute(
  rpc: WsRpcClient,
  sessionKey: string,
  choice: RouteChoice,
): Promise<void> {
  if (choice.startsWith(TIER))
    await rpc.call('router.hold.set', { key: sessionKey, tier: choice.slice(TIER.length) })
  else if (choice.startsWith(MODEL))
    await rpc.call('router.hold.set', { key: sessionKey, model: choice.slice(MODEL.length) })
  else await rpc.call('router.hold.clear', { key: sessionKey })
}

/** The model route of an open chat: the session's route hold. */
export function RoutePicker({ sessionKey }: { sessionKey: string }) {
  const pin = useRoutePin(useRpc(), sessionKey)
  const value = pin.pinnedModel
    ? `${MODEL}${pin.pinnedModel}`
    : pin.pinned
      ? `${TIER}${pin.pinned}`
      : AUTO_ROUTE
  const select = (next: RouteChoice) => {
    if (next.startsWith(TIER)) pin.pin(next.slice(TIER.length))
    else if (next.startsWith(MODEL)) pin.pinModel(next.slice(MODEL.length))
    else pin.clear()
  }
  return <RouteMenu pin={pin} value={value} onSelect={select} className="ml-0.5 min-w-0 shrink" />
}

/**
 * The model route of a chat that does not exist yet (`/new`). A hold belongs
 * to a session, so the choice stays with the page, which puts it on the
 * session it creates (`applyRoute`) before the first message. The routes
 * offered are the gateway's, the same for every chat.
 */
export function NewSessionRoute({
  value,
  disabled,
  onChange,
}: {
  value: RouteChoice
  disabled: boolean
  onChange(next: RouteChoice): void
}) {
  const pin = useRoutePin(useRpc(), newSessionProbeKey('main'))
  return <RouteMenu pin={pin} value={value} onSelect={onChange} disabled={disabled} collapse />
}

function RouteMenu({
  pin,
  value,
  onSelect,
  disabled,
  collapse,
  className,
}: {
  pin: RoutePinApi
  value: RouteChoice
  onSelect(next: RouteChoice): void
  disabled?: boolean
  collapse?: boolean
  className?: string
}) {
  const unpinned = useUnpinnedRoute()
  const label = value.startsWith(MODEL)
    ? t('webChat.routePinnedModel', { model: value.slice(MODEL.length) })
    : value.startsWith(TIER)
      ? t('webChat.routePinnedTier', { tier: value.slice(TIER.length) })
      : unpinned
  // One list, three kinds of route: the prefix tells a tier from a model id.
  const groups = useMemo<PickerGroup[]>(
    () => [
      { id: 'auto', options: [{ value: AUTO_ROUTE, label: unpinned }] },
      {
        id: 'tiers',
        label: t('webChat.routeTiers'),
        options: pin.tiers.map((tier) => ({
          value: `${TIER}${tier.tier}`,
          label: `${tier.tier} · ${tier.model}`,
        })),
      },
      {
        id: 'models',
        label: t('webChat.routeModels'),
        options: pin.models.map((model) => ({
          value: `${MODEL}${model.id}`,
          label: model.name,
          keywords: model.id,
          title: model.id,
        })),
      },
    ],
    [unpinned, pin.tiers, pin.models],
  )
  return (
    <SearchPicker
      label={t('webChat.route')}
      value={value}
      groups={groups}
      onSelect={onSelect}
      onOpenChange={(open) => open && pin.reload()}
      searchLabel={t('webChat.routeSearch')}
      emptyLabel={t('webChat.routeNoMatch')}
      className="chat-menu w-80"
      footer={
        !pin.tiers.length && !pin.models.length ? (
          <p role="status" className="px-2.5 py-2 text-small text-text-muted">
            {t('webChat.routeLoading')}
          </p>
        ) : null
      }
    >
      {/* Without `collapse`, the one toolbar control that gives way on a
          narrow composer, so Send stays inside it. */}
      <ToolbarChip
        aria-label={`${t('webChat.route')}: ${label}`}
        data-pinned={value !== AUTO_ROUTE || undefined}
        disabled={disabled}
        collapse={collapse}
        icon={<Route aria-hidden />}
        label={label}
        className={className}
      />
    </SearchPicker>
  )
}
