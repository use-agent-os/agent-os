import { useMutation, useQueryClient } from '@tanstack/react-query'
import { LoaderCircle } from 'lucide-react'
import { useEffect, useId, useRef, useState } from 'react'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { ModalShell } from '@/components/ModalShell'
import type { PermissionMode } from '@/services/approval-monitor'
import {
  permissionBypassWarning,
  permissionModeLabel,
  permissionModeOptions,
} from '@/views/approvals/logic'
import type { SettingsSnapshot } from '@/views/settings/snapshot'
import { Button } from '~/components/ui/button'
import { t, type MessageKey } from '~/i18n'
import { useGateway } from '~/stores/gateway'
import {
  isUnauthorized,
  MODE_PATH,
  saveFailure,
  savedMode,
  type ModeDraft,
} from '../approvals/logic'
import { useDraft } from '../memory/drafts'
import { Card, Choices, Head, Notice } from '../parts'
import { PendingRestartNotice } from '../PendingRestartNotice'
import { SNAPSHOT_KEY, useConfigSnapshot, withRevision } from '../use-snapshot'
import { keepFocus, useArrivalFocus } from './focus'

function fill(key: MessageKey, vars: Record<string, string>): string {
  return Object.entries(vars).reduce(
    (text, [name, value]) => text.replace(`{${name}}`, () => value),
    t(key),
  )
}

/** The gateway the app talks to: a reply that comes after a switch is another one's. */
const gatewayNow = () => useGateway.getState().status.url

/**
 * Settings › Approvals: the owner's default permission mode
 * (`permissions.mode`) on the connected gateway. It only edits that setting:
 * what waits for an answer is decided in its chat and in Needs you.
 */
export function ApprovalsPane() {
  useArrivalFocus('approvals')
  const queryClient = useQueryClient()
  const { connected, query, snapshot, reload } = useConfigSnapshot()
  const url = useGateway((s) => s.status.url) ?? ''

  // Another gateway: what is on screen was the last one's.
  const shownUrl = useRef(url)
  useEffect(() => {
    if (shownUrl.current === url) return
    shownUrl.current = url
    void queryClient.resetQueries({ queryKey: SNAPSHOT_KEY })
  }, [url, queryClient])

  const retry = (
    <Button disabled={query.isFetching} onClick={() => void reload()}>
      {t('settings.approvals.retry')}
    </Button>
  )
  const saved = snapshot ? savedMode(snapshot) : null

  return (
    <>
      <Head title={t('settings.section.approvals')} blurb={t('settings.section.approvals.blurb')} />
      {!connected ? (
        <Notice tone="info">{t('settings.offline')}</Notice>
      ) : query.isError ? (
        <Notice tone="danger" action={retry}>
          {isUnauthorized(query.error)
            ? t('settings.approvals.unauthorized')
            : t('settings.loadFailed')}
        </Notice>
      ) : !snapshot || !saved ? (
        <div className="flex items-center gap-2 text-muted-foreground">
          <LoaderCircle className="stg-spin size-3.5" strokeWidth={1.75} aria-hidden />
          {t('settings.loading')}
        </div>
      ) : saved.kind === 'invalid' ? (
        <Notice tone="danger" action={retry}>
          {t('settings.approvals.invalid')}
        </Notice>
      ) : (
        // Its own state per gateway: no pick, question or error is carried over.
        <ModeCard key={url} url={url} snapshot={snapshot} saved={saved} reload={reload} />
      )}
    </>
  )
}

function ModeCard({
  url,
  snapshot,
  saved,
  reload,
}: {
  url: string
  snapshot: SettingsSnapshot
  saved: Extract<ReturnType<typeof savedMode>, { kind: 'known' }>
  reload: () => Promise<void>
}) {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const groupRef = useRef<HTMLDivElement>(null)
  const { draft, setDraft, revert } = useDraft<ModeDraft | null>(`approvals:${url}`, null)
  const [asking, setAsking] = useState(false)
  // Two clicks can arrive before the first one's render greys the button out.
  const writing = useRef(false)

  // A pick that the gateway already has is no change.
  const picked = draft && draft.mode !== saved.mode ? draft : null
  const mode = picked?.mode ?? saved.mode
  const settled = draft !== null && picked === null
  useEffect(() => {
    // Forget it, or it would come back once the gateway moves on again.
    if (settled) revert()
  }, [settled, revert])
  const revision = snapshot.revision ?? null

  const checked = () => groupRef.current?.querySelector<HTMLElement>('[aria-checked="true"]')

  const save = useMutation({
    mutationFn: (next: PermissionMode) =>
      rpc.call<{ restartRequired?: boolean } | null>(
        'config.patch',
        withRevision(snapshot, { patches: { [MODE_PATH]: next } }),
      ),
    onMutate: () => ({ gateway: gatewayNow() }),
    onSuccess: async (res, _next, { gateway }) => {
      if (gatewayNow() === gateway) {
        // The chat's Run modes name what Default stands for from their own read.
        await Promise.all([reload(), queryClient.invalidateQueries({ queryKey: ['config.get'] })])
      }
      revert()
      if (gatewayNow() !== gateway) return
      toast.success(
        t(res?.restartRequired ? 'settings.restartRequired' : 'settings.approvals.saved'),
        { id: 'stg-approvals' },
      )
    },
    // Read again: the page then shows what the gateway has, whatever became of the write.
    onError: () => reload(),
    onSettled: () => {
      writing.current = false
      keepFocus(groupRef.current, checked)
    },
  })
  const saving = save.isPending

  const blocked = Boolean(snapshot.writeBlocked)
  const readOnly = blocked || revision === null
  const conflict = picked !== null && !saving && picked.revision !== revision
  const maySave = picked !== null && !readOnly && !conflict && !saving
  const failure = picked && save.isError ? saveFailure(save.error) : null

  function pick(next: PermissionMode) {
    if (next === mode) return
    save.reset()
    if (next === saved.mode) revert()
    else setDraft({ mode: next, revision: picked?.revision ?? revision })
  }

  function write() {
    if (!picked || !maySave || writing.current) return
    writing.current = true
    save.mutate(picked.mode)
  }

  function submit() {
    if (!maySave) return
    if (mode === 'bypass') setAsking(true)
    else write()
  }

  return (
    <>
      {blocked ? (
        <Notice tone="danger">{t('settings.writeBlocked')}</Notice>
      ) : revision === null ? (
        <Notice>{t('settings.approvals.noRevision')}</Notice>
      ) : snapshot.pendingRestart ? (
        <PendingRestartNotice />
      ) : null}
      {conflict ? (
        <Notice
          action={
            <Button
              disabled={readOnly}
              onClick={() => {
                save.reset()
                setAsking(false)
                setDraft({ mode, revision })
                keepFocus(groupRef.current, checked)
              }}
            >
              {t('settings.approvals.conflict.keep')}
            </Button>
          }
        >
          {fill('settings.approvals.conflict', {
            saved: permissionModeLabel(saved.mode),
            picked: permissionModeLabel(mode),
          })}
        </Notice>
      ) : null}

      <Card
        title={t('settings.approvals.mode')}
        blurb={t('settings.approvals.mode.blurb')}
        footNote={
          failure ? (
            <span className="stg-error" role="alert">
              {failure.kind === 'other'
                ? fill('settings.approvals.failed', { message: failure.message })
                : fill(`settings.approvals.failed.${failure.kind}`, { message: failure.message })}
            </span>
          ) : picked ? (
            t('settings.approvals.saveNote')
          ) : saved.from === 'unset' ? (
            t('settings.approvals.unset')
          ) : saved.from === 'legacy' ? (
            fill('settings.approvals.legacy', { mode: permissionModeLabel(saved.mode) })
          ) : undefined
        }
        foot={
          picked ? (
            <>
              <Button
                disabled={saving}
                onClick={() => {
                  save.reset()
                  revert()
                  keepFocus(groupRef.current, checked)
                }}
              >
                {t('settings.revert')}
              </Button>
              <Button variant="primary" disabled={!maySave} onClick={submit}>
                {saving ? t('settings.approvals.saving') : t('settings.save')}
              </Button>
            </>
          ) : undefined
        }
      >
        <div ref={groupRef}>
          <Choices
            arrows
            columns={1}
            label={t('settings.approvals.mode')}
            value={mode}
            disabled={readOnly || saving}
            options={permissionModeOptions().map(({ value, label, desc }) => ({
              value,
              title: label,
              blurb: desc,
            }))}
            onChange={pick}
          />
        </div>
        {mode === 'bypass' ? <Notice tone="danger">{permissionBypassWarning()}</Notice> : null}
        <p className="stg-card__note">{t('settings.approvals.scope')}</p>
      </Card>

      {/* Gone by itself when the setting moved on under the question. */}
      {asking && maySave && mode === 'bypass' ? (
        <BypassDialog
          onCancel={() => setAsking(false)}
          onConfirm={() => {
            setAsking(false)
            write()
          }}
        />
      ) : null}
    </>
  )
}

function BypassDialog({ onCancel, onConfirm }: { onCancel: () => void; onConfirm: () => void }) {
  const titleId = useId()
  const bodyId = useId()
  return (
    <ModalShell
      role="alertdialog"
      labelledBy={titleId}
      describedBy={bodyId}
      onClose={onCancel}
      overlayClassName="stg-confirm__overlay"
      className="stg-confirm"
    >
      <h2 id={titleId}>{t('settings.approvals.confirm.title')}</h2>
      <p id={bodyId}>{permissionBypassWarning()}</p>
      <div className="stg-confirm__actions">
        <Button onClick={onCancel}>{t('settings.approvals.confirm.cancel')}</Button>
        <Button variant="danger" onClick={onConfirm}>
          {t('settings.approvals.confirm.save')}
        </Button>
      </div>
    </ModalShell>
  )
}
