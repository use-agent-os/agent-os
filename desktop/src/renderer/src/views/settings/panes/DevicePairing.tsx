import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useId, useState } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { useConnection } from '@/stores/connection'
import { pairThisDevice } from '~/app/device-link'
import { Button } from '~/components/ui/button'
import { t, type MessageKey } from '~/i18n'
import { type DeviceHold, useDeviceAccess } from '~/stores/device-access'
import { errorCode, errorText } from '~/views/trading/logic'
import { Card, Notice, Pill, Row, Value } from '../parts'

export const DEVICES_KEY = ['settings', 'devices'] as const

function fill(key: MessageKey, vars: Record<string, string | number>): string {
  return Object.entries(vars).reduce(
    (text, [name, value]) => text.replace(`{${name}}`, String(value)),
    t(key),
  )
}

/** A pairing code as typed: letters and digits, upper case, no separators. */
export function normalizePairingCode(raw: string): string {
  return raw.replace(/[^0-9a-z]/gi, '').toUpperCase()
}

function pairFailure(err: unknown): string {
  const message = err instanceof Error ? err.message : ''
  if (message === 'NO_DEVICE_KEY' || message === 'NOT_REMEMBERED') {
    return t('settings.devices.pair.noKey')
  }
  if (message === 'GATEWAY_MISMATCH') return t('settings.devices.pair.mismatch')
  if (errorCode(err) === 'devices.already_paired') return t('settings.devices.pair.alreadyPaired')
  return fill('settings.devices.pair.failed', { reason: errorText(err) })
}

/**
 * Settings › Gateway: what this Mac is to a gateway that asks for paired
 * devices. A gateway that asks for no device shows nothing. Held for
 * pairing, it depends on why (`DeviceAccess.hold`): never paired shows the
 * code field; paired but Touch ID not confirmed shows a retry, since a new
 * code would change nothing; paired and refused by the gateway, or paired at
 * another address, shows the code field with what happened. Paired, it says
 * so (and warns when the gateway's device list went back in time).
 */
export function PairThisDeviceCard() {
  const access = useDeviceAccess()
  // Decided before anything that needs the gateway client: a gateway that
  // asks for no device mounts nothing.
  if (!access.required) return null
  if (access.enroll) {
    if (access.hold === 'not_confirmed') return <ConfirmAgain />
    return <PairForm hold={access.hold} />
  }
  if (!access.proved) return null
  return (
    <Card
      title={t('settings.devices.paired')}
      blurb={t('settings.devices.paired.blurb')}
      action={<Pill tone="ok">{t('settings.security.ready')}</Pill>}
    >
      {access.rolledBackFrom !== null ? (
        <Notice tone="danger">
          <span data-testid="device-rolled-back">
            {fill('settings.devices.rolledBack', { seen: access.rolledBackFrom })}
          </span>
        </Notice>
      ) : null}
    </Card>
  )
}

function ConfirmAgain() {
  const rpc = useRpc()
  return (
    <Card
      title={t('settings.devices.confirm.title')}
      blurb={t('settings.devices.confirm.blurb')}
      action={
        <Button
          variant="primary"
          onClick={() => rpc.reconnect({ force: true })}
          data-testid="device-confirm-retry"
        >
          {t('settings.devices.confirm.retry')}
        </Button>
      }
    >
      {null}
    </Card>
  )
}

function PairForm({ hold }: { hold: DeviceHold | null }) {
  const rpc = useRpc()
  const ids = { code: useId(), label: useId() }
  const [code, setCode] = useState('')
  const [label, setLabel] = useState(t('settings.devices.pair.label.default'))
  const pair = useMutation({
    mutationFn: () => pairThisDevice(rpc, normalizePairingCode(code), label),
    onSuccess: () => {
      setCode('')
      toast.success(t('settings.devices.pair.done'), { id: 'stg-device-pair' })
    },
  })

  const ready = normalizePairingCode(code).length === 8 && !pair.isPending
  return (
    <Card title={t('settings.devices.pair.title')} blurb={t('settings.devices.pair.blurb')}>
      {hold === 'rejected' || hold === 'host_mismatch' ? (
        <Notice tone="warn">
          <span data-testid={`device-hold-${hold}`}>
            {t(
              hold === 'rejected'
                ? 'settings.devices.hold.rejected'
                : 'settings.devices.hold.hostMismatch',
            )}
          </span>
        </Notice>
      ) : null}
      <Row
        label={t('settings.devices.pair.code')}
        htmlFor={ids.code}
        help={t('settings.devices.pair.code.help')}
      >
        <input
          id={ids.code}
          className="mac-input"
          data-mono="true"
          data-short="true"
          autoComplete="off"
          autoCapitalize="characters"
          spellCheck={false}
          maxLength={16}
          value={code}
          onChange={(e) => setCode(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && ready) pair.mutate()
          }}
          data-testid="device-pair-code"
        />
      </Row>
      <Row
        label={t('settings.devices.pair.label')}
        htmlFor={ids.label}
        help={t('settings.devices.pair.label.help')}
      >
        <input
          id={ids.label}
          className="mac-input"
          autoComplete="off"
          maxLength={64}
          value={label}
          onChange={(e) => setLabel(e.target.value)}
        />
      </Row>
      <Row label="">
        <Button
          variant="primary"
          disabled={!ready}
          aria-busy={pair.isPending || undefined}
          onClick={() => pair.mutate()}
          data-testid="device-pair-submit"
        >
          {pair.isPending ? t('settings.devices.pair.pairing') : t('settings.devices.pair.submit')}
        </Button>
      </Row>
      {pair.isError ? (
        <Notice tone="danger">
          <span data-testid="device-pair-error">{pairFailure(pair.error)}</span>
        </Notice>
      ) : null}
    </Card>
  )
}

interface DeviceRow {
  deviceId: string
  label: string
  createdAt: number
  lastUsedAt: number | null
  current: boolean
}

interface DeviceList {
  devices: DeviceRow[]
  state: string
}

function parseList(res: unknown): DeviceList {
  const body = (res ?? {}) as { devices?: unknown; state?: unknown }
  const devices = Array.isArray(body.devices) ? body.devices : []
  return {
    state: typeof body.state === 'string' ? body.state : 'verified',
    devices: devices.flatMap((raw): DeviceRow[] => {
      const d = (raw ?? {}) as Record<string, unknown>
      if (typeof d.deviceId !== 'string' || !d.deviceId) return []
      return [
        {
          deviceId: d.deviceId,
          label: typeof d.label === 'string' && d.label ? d.label : d.deviceId,
          createdAt: typeof d.createdAt === 'number' ? d.createdAt : 0,
          lastUsedAt: typeof d.lastUsedAt === 'number' ? d.lastUsedAt : null,
          current: d.current === true,
        },
      ]
    }),
  }
}

/**
 * Settings › Security: the devices the gateway accepts from the network,
 * revoking one, and a pairing code for a new one. The gateway decides who
 * may do which (`rpc_devices.py`): the list is the owner's, codes and
 * revocation are for the app that started the gateway, or its machine with
 * the vault password. A gateway without the feature shows nothing.
 */
export function PairedDevicesCard() {
  const connected = useConnection((s) => s.state === 'connected')
  const enroll = useDeviceAccess((s) => s.enroll)
  // Nothing to list without a gateway, or from a connection it has not let in.
  return connected && !enroll ? <DeviceList /> : null
}

function DeviceList() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const passwordId = useId()
  const [confirming, setConfirming] = useState<string | null>(null)
  const [needsPassword, setNeedsPassword] = useState(false)
  const [password, setPassword] = useState('')
  const [minted, setMinted] = useState<string | null>(null)

  // A connection a paired device signed lists the devices and changes
  // nothing: the gateway refuses it both calls until requests are signed.
  const viaDevice = useDeviceAccess((s) => s.proved)
  const methods = rpc.methods
  const supported = !methods || methods.includes('devices.list')
  const list = useQuery({
    queryKey: DEVICES_KEY,
    enabled: supported,
    retry: false,
    queryFn: async () => parseList(await rpc.call('devices.list', {})),
  })

  const revoke = useMutation({
    mutationFn: (deviceId: string) => rpc.call('devices.revoke', { deviceId }),
    onSuccess: () => {
      setConfirming(null)
      toast.success(t('settings.devices.revoked'), { id: 'stg-device' })
      void queryClient.invalidateQueries({ queryKey: DEVICES_KEY })
    },
    onError: (err) => {
      setConfirming(null)
      toast.error(fill('settings.devices.failed', { reason: errorText(err) }), { id: 'stg-device' })
    },
  })

  const mint = useMutation({
    mutationFn: async () => {
      const res = await rpc.call<{ code?: unknown }>(
        'devices.pair.mint',
        needsPassword ? { password } : {},
      )
      return typeof res?.code === 'string' ? res.code : ''
    },
    onSuccess: (code) => {
      setMinted(code || null)
      setPassword('')
      setNeedsPassword(false)
    },
    onError: (err) => {
      setMinted(null)
      setPassword('')
      if (errorCode(err) === 'devices.password_required') {
        setNeedsPassword(true)
        return
      }
      toast.error(fill('settings.devices.failed', { reason: errorText(err) }), { id: 'stg-device' })
    },
  })

  if (!supported) return null

  const data = list.data
  return (
    <Card
      title={t('settings.devices.list.title')}
      blurb={t('settings.devices.list.blurb')}
      foot={
        viaDevice ? undefined : (
          <Button
            disabled={mint.isPending || (needsPassword && !password)}
            aria-busy={mint.isPending || undefined}
            onClick={() => mint.mutate()}
            data-testid="device-mint"
          >
            {t('settings.devices.mint')}
          </Button>
        )
      }
    >
      {viaDevice ? (
        <p className="stg-card__note" data-testid="device-list-on-gateway">
          {t('settings.devices.list.onGateway')}
        </p>
      ) : null}
      {list.isError ? (
        <Notice tone="info">{t('settings.devices.list.unavailable')}</Notice>
      ) : data?.state === 'tampered' ? (
        <Notice tone="danger">{t('settings.devices.list.tampered')}</Notice>
      ) : data && data.devices.length === 0 ? (
        <p className="stg-card__note">{t('settings.devices.list.empty')}</p>
      ) : null}
      {(data?.devices ?? []).map((device) => (
        <Row
          key={device.deviceId}
          label={device.label}
          help={
            <>
              <Value>{device.deviceId}</Value>{' '}
              {device.lastUsedAt
                ? fill('settings.devices.list.lastUsed', {
                    when: new Date(device.lastUsedAt).toLocaleString(),
                  })
                : t('settings.devices.list.never')}
            </>
          }
        >
          {device.current ? <Pill tone="ok">{t('settings.devices.list.thisDevice')}</Pill> : null}
          {data?.state === 'provisional' ? (
            <Pill tone="warn">{t('settings.devices.list.provisional')}</Pill>
          ) : null}
          {viaDevice ? null : (
            <Button
              variant={confirming === device.deviceId ? 'danger' : undefined}
              disabled={revoke.isPending}
              onClick={() => {
                if (confirming === device.deviceId) revoke.mutate(device.deviceId)
                else setConfirming(device.deviceId)
              }}
              onBlur={() => setConfirming((id) => (id === device.deviceId ? null : id))}
              data-testid={`device-revoke-${device.deviceId}`}
            >
              {confirming === device.deviceId
                ? fill('settings.devices.revoke.confirm', { label: device.label })
                : t('settings.devices.revoke')}
            </Button>
          )}
        </Row>
      ))}
      {needsPassword ? (
        <Row
          label={t('settings.devices.mint.password')}
          htmlFor={passwordId}
          help={t('settings.devices.mint.password.help')}
        >
          <input
            id={passwordId}
            className="mac-input"
            type="password"
            autoComplete="off"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && password && !mint.isPending) mint.mutate()
            }}
            data-testid="device-mint-password"
          />
        </Row>
      ) : null}
      {minted ? (
        <Notice tone="ok">
          <span className="stg-notice__title" data-mono="true" data-testid="device-mint-code">
            {minted.replace(/^(.{4})(.{4})$/, '$1-$2')}
          </span>
          {t('settings.devices.mint.code')}
        </Notice>
      ) : null}
    </Card>
  )
}
