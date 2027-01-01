import { useId, useState, type FormEvent } from 'react'
import { t, type MessageKey } from '@/i18n'
import '@/i18n/en/webTrading'
import { errorText, parseAmount } from '@/views/trading/logic'
import type { Mandate } from '@/views/trading/types'
import { Button } from '@/web/components/ui/button'
import { Input } from '@/web/components/ui/input'
import { isSignCancelled, useTradingWrite, type TradingWriteMethod } from './writes'

// What a paired browser does to a standing order that is already there:
// pause it, resume it, stop it for good, or make it act now. Pausing and
// stopping are the safe direction and are not signed; resuming, acting now
// and changing a recurring buy's terms are.

interface Methods {
  id: string
  pause: TradingWriteMethod
  resume: TradingWriteMethod
  stop: TradingWriteMethod
  now: TradingWriteMethod
}

export const CONTROLS = {
  dca: {
    id: 'mandateId',
    pause: 'trading.dca.pause',
    resume: 'trading.dca.resume',
    stop: 'trading.dca.stop',
    now: 'trading.dca.run',
  },
  trigger: {
    id: 'triggerId',
    pause: 'trading.trigger.pause',
    resume: 'trading.trigger.resume',
    stop: 'trading.trigger.stop',
    now: 'trading.trigger.fire',
  },
  bracket: {
    id: 'bracketId',
    pause: 'trading.bracket.pause',
    resume: 'trading.bracket.resume',
    stop: 'trading.bracket.stop',
    now: 'trading.bracket.fire',
  },
} as const satisfies Record<string, Methods>

export type ControlKind = keyof typeof CONTROLS

/** Running: a recurring buy that is `active`, a trigger or bracket that is `armed`. */
const RUNNING: ReadonlySet<string> = new Set(['active', 'armed'])

export function AutomationControls({
  kind,
  id,
  status,
  onEdit,
}: {
  kind: ControlKind
  id: string
  status: string
  /** A recurring buy's terms can be changed: opens its form. */
  onEdit?: () => void
}) {
  const write = useTradingWrite()
  const [stopping, setStopping] = useState(false)
  const methods = CONTROLS[kind]
  const running = RUNNING.has(status)
  if (!running && status !== 'paused') return null
  const send = (
    method: TradingWriteMethod,
    done: MessageKey,
    extra: Record<string, unknown> = {},
  ) => write.mutate({ method, params: { [methods.id]: id, ...extra }, done: t(done) })
  const busy = write.isPending

  if (stopping)
    return (
      <div className="flex flex-wrap items-center justify-end gap-2" data-testid="trd-controls">
        <span className="trd-note">{t('webTrading.autoStopAsk')}</span>
        <Button
          variant="outline"
          size="sm"
          disabled={busy}
          onClick={() => {
            setStopping(false)
            send(methods.stop, 'webTrading.autoStopped')
          }}
        >
          {t('webTrading.autoStopYes')}
        </Button>
        <Button variant="ghost" size="sm" onClick={() => setStopping(false)}>
          {t('webTrading.autoStopNo')}
        </Button>
      </div>
    )
  return (
    <div className="flex flex-wrap items-center justify-end gap-2" data-testid="trd-controls">
      {running ? (
        <Button
          variant="outline"
          size="sm"
          disabled={busy}
          onClick={() => send(methods.pause, 'webTrading.autoPaused')}
        >
          {t('webTrading.autoPause')}
        </Button>
      ) : (
        <Button
          variant="outline"
          size="sm"
          disabled={busy}
          onClick={() => send(methods.resume, 'webTrading.autoResumed')}
        >
          {t('webTrading.autoResume')}
        </Button>
      )}
      {kind === 'bracket' ? (
        <>
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => send(methods.now, 'webTrading.autoFired', { leg: 'tp' })}
          >
            {t('webTrading.autoFireTp')}
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => send(methods.now, 'webTrading.autoFired', { leg: 'sl' })}
          >
            {t('webTrading.autoFireSl')}
          </Button>
        </>
      ) : (
        <Button
          variant="outline"
          size="sm"
          disabled={busy}
          onClick={() =>
            send(methods.now, kind === 'dca' ? 'webTrading.autoRan' : 'webTrading.autoFired')
          }
        >
          {t(kind === 'dca' ? 'webTrading.autoRunNow' : 'webTrading.autoFireNow')}
        </Button>
      )}
      {onEdit ? (
        <Button variant="outline" size="sm" disabled={busy} onClick={onEdit}>
          {t('webTrading.autoEdit')}
        </Button>
      ) : null}
      <Button variant="ghost" size="sm" disabled={busy} onClick={() => setStopping(true)}>
        {t('webTrading.autoStop')}
      </Button>
    </div>
  )
}

/** How often a recurring buy runs, in seconds. */
export const EVERY_CHOICES: readonly { seconds: number; key: MessageKey }[] = [
  { seconds: 3600, key: 'webTrading.everyHour' },
  { seconds: 14400, key: 'webTrading.every4Hours' },
  { seconds: 86400, key: 'webTrading.everyDay' },
  { seconds: 604800, key: 'webTrading.everyWeek' },
]

/** A typed dollar figure or count: a number above zero, or null. */
export function positive(text: string): number | null {
  const parsed = parseAmount(text)
  if (parsed === null) return null
  const n = Number(parsed)
  return Number.isFinite(n) && n > 0 ? n : null
}

/**
 * Change a recurring buy's terms. Only what was changed is sent, and the
 * passkey's sheet lists each change before it is signed.
 */
export function DcaEdit({ mandate, onDone }: { mandate: Mandate; onDone: () => void }) {
  const write = useTradingWrite()
  const id = useId()
  const [each, setEach] = useState(String(mandate.budget.usdPerRun))
  const [cap, setCap] = useState(String(mandate.budget.capUsd))
  const [every, setEvery] = useState(mandate.schedule.everySeconds)
  const [problem, setProblem] = useState<string | null>(null)
  const eachUsd = positive(each)
  const capUsd = positive(cap)
  const changes: Record<string, number> = {}
  if (eachUsd !== null && eachUsd !== mandate.budget.usdPerRun) changes.usdPerRun = eachUsd
  if (capUsd !== null && capUsd !== mandate.budget.capUsd) changes.capUsd = capUsd
  if (every !== mandate.schedule.everySeconds) changes.everySeconds = every
  const valid = eachUsd !== null && capUsd !== null
  const ready = valid && Object.keys(changes).length > 0 && !write.isPending
  const choices = EVERY_CHOICES.some((c) => c.seconds === mandate.schedule.everySeconds)
    ? EVERY_CHOICES
    : null
  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!ready) return
    setProblem(null)
    write.mutate(
      {
        method: 'trading.dca.update',
        params: { mandateId: mandate.id, ...changes },
        done: t('webTrading.autoUpdated'),
        quiet: true,
      },
      {
        onSuccess: onDone,
        onError: (err) => {
          if (!isSignCancelled(err)) setProblem(errorText(err))
        },
      },
    )
  }
  return (
    <form onSubmit={submit} className="flex flex-wrap items-end gap-2" data-testid="trd-dca-edit">
      <label className="flex w-28 flex-col gap-1" htmlFor={`${id}-each`}>
        <span className="trd-note">{t('webTrading.dcaEach')}</span>
        <Input
          id={`${id}-each`}
          inputMode="decimal"
          value={each}
          aria-invalid={eachUsd === null || undefined}
          onChange={(e) => setEach(e.target.value)}
        />
      </label>
      <label className="flex w-28 flex-col gap-1" htmlFor={`${id}-cap`}>
        <span className="trd-note">{t('webTrading.dcaCap')}</span>
        <Input
          id={`${id}-cap`}
          inputMode="decimal"
          value={cap}
          aria-invalid={capUsd === null || undefined}
          onChange={(e) => setCap(e.target.value)}
        />
      </label>
      {choices ? (
        <label className="flex flex-col gap-1" htmlFor={`${id}-every`}>
          <span className="trd-note">{t('webTrading.dcaEvery')}</span>
          <select
            id={`${id}-every`}
            className="field trd-select"
            value={every}
            onChange={(e) => setEvery(Number(e.target.value))}
          >
            {choices.map((c) => (
              <option key={c.seconds} value={c.seconds}>
                {t(c.key)}
              </option>
            ))}
          </select>
        </label>
      ) : null}
      <Button type="submit" variant="primary" size="sm" disabled={!ready}>
        {t('webTrading.autoSave')}
      </Button>
      <Button type="button" variant="ghost" size="sm" onClick={onDone}>
        {t('webTrading.autoStopNo')}
      </Button>
      {problem ? (
        <p role="alert" className="w-full text-small text-danger">
          {problem}
        </p>
      ) : null}
    </form>
  )
}
