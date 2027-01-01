import { useQueryClient } from '@tanstack/react-query'
import {
  AlertCircle,
  Code2,
  FileText,
  Globe,
  ListChecks,
  Paperclip,
  Sparkles,
  type LucideIcon,
} from 'lucide-react'
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type DragEvent,
  type KeyboardEvent,
} from 'react'
import { useNavigate, useSearchParams } from 'react-router'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webChat'
import { blockedBecause, gate, requireConnection } from '@/lib/disabled-reason'
import { newIdempotencyKey, RpcError } from '@/lib/ws-rpc'
import { usePreferences } from '@/stores/preferences'
import { useAttachments } from '@/views/chat/Attachments'
import { outgoingAttachment, readPromptFromUrl } from '@/views/chat/logic'
import { ErrorState } from '@/web/components/ui/states'
import { createSessionOptimistic, discardEmptySession, useAgents } from '@/web/shell/session-data'
import { sessionKeyToPath } from '@/web/shell/session-url'
import { CREATED } from '@/web/shell/use-destination'
import { useShell } from '@/web/shell/shell-store'
import { useDisplayedConnection } from '@/web/shell/use-displayed-connection'
import { useMediaQuery } from '@/web/shell/use-media-query'
import '@/web/styles/chat.css'
import { AgentSwitcher } from './agent-switcher/AgentSwitcher'
import { StageBackdrop, StageHeading, StageMascot } from './ChatStage'
import {
  isSignCancelled,
  lockChat,
  putStatus,
  refreshUnlock,
  unlockChat,
  useBrowserSession,
} from './chat-unlock'
import { handOver } from './first-message'
import { NewSessionUnlock } from './composer/NewSessionUnlock'
import { composerEnterAction } from './composer/keys'
import { AttachmentTray, SendButton, ToolbarButton } from './composer/parts'
import { useComposerVoice, VoiceControls, VoiceWave } from './composer/voice'
import { applyRoute, AUTO_ROUTE, NewSessionRoute, type RouteChoice } from './composer/RoutePicker'

const MAX_HEIGHT_PX = 320

const SUGGESTIONS: ReadonlyArray<{
  icon: LucideIcon
  label: Parameters<typeof t>[0]
  prompt: Parameters<typeof t>[0]
}> = [
  {
    icon: FileText,
    label: 'webChat.newSuggestSummarise',
    prompt: 'webChat.newSuggestSummarisePrompt',
  },
  { icon: ListChecks, label: 'webChat.newSuggestPlan', prompt: 'webChat.newSuggestPlanPrompt' },
  { icon: Globe, label: 'webChat.newSuggestSearch', prompt: 'webChat.newSuggestSearchPrompt' },
  { icon: Code2, label: 'webChat.newSuggestReview', prompt: 'webChat.newSuggestReviewPrompt' },
]

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

/**
 * `/new` (chat spec "New session page"): the front door. A greeting over one
 * large composer whose toolbar carries the agent and model route as
 * menu chips, starter suggestions and keyboard hints. Start creates the session, sends
 * the message and opens it; on failure the draft and attachments stay and
 * the error shows.
 */
export function NewSessionPage() {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const agents = useAgents()
  const filteredAgent = useShell((s) => s.filters.agent)
  const connection = useDisplayedConnection()
  const sendShortcut = usePreferences((s) => s.sendShortcut)
  const touch = useMediaQuery('(pointer: coarse)')
  const [agent, setAgent] = useState<string | null>(params.get('agent'))
  // `?prompt=` (the Skills page's Use) prefills the message once.
  const [text, setText] = useState(() => readPromptFromUrl(params.toString()) ?? '')
  useEffect(() => {
    if (!params.has('prompt')) return
    const next = new URLSearchParams(params)
    next.delete('prompt')
    setParams(next, { replace: true })
  }, [params, setParams])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)
  // A session created ahead of the first message (an Unlock before Start, or
  // a Start whose first message then failed): Start with the same choices
  // sends into it instead of creating another. `route` is the one it has now.
  const [created, setCreated] = useState<{
    key: string
    agent: string
    route: RouteChoice
  } | null>(null)
  const [route, setRoute] = useState<RouteChoice>(AUTO_ROUTE)
  // The session this page created that is known to hold no message. Given up
  // on (other choices, or leaving the page), it is deleted, not left in the
  // list; a Start or Unlock still running on it settles first.
  const emptyKey = useRef<string | null>(null)
  const working = useRef(false)
  const stopWatching = useRef<(() => void) | null>(null)
  const discardEmpty = () => {
    const key = emptyKey.current
    emptyKey.current = null
    if (!key) return
    setCreated((made) => (made?.key === key ? null : made))
    void discardEmptySession(rpc, queryClient, key)
  }
  const abandonEmpty = () => {
    if (!working.current) return discardEmpty()
    // The user may open and leave the chat before Start or Unlock settles.
    // Once opened, it no longer belongs to this page.
    if (stopWatching.current) return
    const adopt = () => {
      if (emptyKey.current === useShell.getState().openSession) emptyKey.current = null
    }
    adopt()
    stopWatching.current = useShell.subscribe(adopt)
  }
  const settle = () => {
    working.current = false
    if (!stopWatching.current) return
    stopWatching.current()
    stopWatching.current = null
    discardEmpty()
  }
  const onLeave = useRef(abandonEmpty)
  useEffect(() => {
    onLeave.current = abandonEmpty
  })
  useEffect(() => () => onLeave.current(), [])
  const [unlocking, setUnlocking] = useState(false)
  const browser = useBrowserSession()
  const attachments = useAttachments()
  const fileInput = useRef<HTMLInputElement>(null)
  const textarea = useRef<HTMLTextAreaElement>(null)
  // Voice input: the take replaces the prompt field with its waveform.
  const field = useRef<HTMLDivElement>(null)
  const { voice, take, height: waveHeight } = useComposerVoice(field, textarea, setText)
  const reasonId = useId()

  // Grow with the content up to a cap, then scroll inside.
  useLayoutEffect(() => {
    const el = textarea.current
    if (!el) return
    el.style.height = 'auto'
    const needed = el.scrollHeight
    el.style.height = `${Math.min(needed, MAX_HEIGHT_PX)}px`
    el.style.overflowY = needed > MAX_HEIGHT_PX ? 'auto' : 'hidden'
  }, [text])

  const loading = agents.isPending
  const isAgent = (id: string | null | undefined): id is string =>
    Boolean(id) && Boolean(agents.data?.some((a) => a.id === id))
  const chosenAgent = [agent, filteredAgent].find(isAgent) ?? agents.data?.[0]?.id ?? null
  const listError = agents.error
  const uploading = attachments.attachments.some(
    (a) => a.kind === 'uploading' || a.kind === 'inline_pending',
  )
  const emptyDraft = !text.trim() && attachments.attachments.length === 0
  const startGate = gate(
    requireConnection(connection),
    loading ? blockedBecause(t('webChat.newLoading')) : null,
    !loading && !chosenAgent ? blockedBecause(t('webChat.newNoAgent')) : null,
    uploading ? blockedBecause(t('webChat.waitingUploads')) : null,
    emptyDraft ? blockedBecause(t('webChat.emptyDraft')) : null,
  )
  // "Type a message first" and "Loading…" are the resting states: a tooltip
  // and a description. Anything the user must act on is printed under the card.
  const quietReason =
    startGate.reason === t('webChat.emptyDraft') || startGate.reason === t('webChat.newLoading')

  const ahead = created && created.agent === chosenAgent ? created : null
  const createdKey = ahead?.key ?? null

  // The choices change under a session made ahead: Start makes another, and
  // the one left behind, unlocked or not, is locked (nothing will be sent there).
  const leaveCreated = () => {
    if (!created) return
    if (browser) void lockChat(rpc, created.key).catch(() => {})
    setCreated(null)
    abandonEmpty()
  }
  const chooseAgent = (value: string) => {
    if (value !== chosenAgent) leaveCreated()
    setAgent(value)
  }

  const sessionFor = async (agentId: string): Promise<string> => {
    // Not sending into the one made before: it is left behind.
    if (!createdKey) discardEmpty()
    const key =
      createdKey ??
      (await createSessionOptimistic(rpc, queryClient, {
        agentId,
      }))
    if (!createdKey) emptyKey.current = key
    setCreated({
      key,
      agent: agentId,
      route: ahead?.route ?? AUTO_ROUTE,
    })
    return key
  }

  // Unlock before the first message: the session is made now, so its first
  // turn already runs at the gateway's permission mode.
  const unlockFirst = async () => {
    if (!chosenAgent || busy || unlocking) return
    setUnlocking(true)
    setError(null)
    working.current = true
    let key: string
    try {
      key = await sessionFor(chosenAgent)
    } catch (e) {
      setError(t('webChat.newFailed', { message: errorMessage(e) }))
      setUnlocking(false)
      settle()
      return
    }
    try {
      if (!putStatus(await unlockChat(rpc, key))) void refreshUnlock(rpc, key)
    } catch (err) {
      if (!isSignCancelled(err))
        toast.error(t('webChat.unlockFailed', { message: errorMessage(err) }))
      void refreshUnlock(rpc, key)
    } finally {
      setUnlocking(false)
      settle()
    }
  }

  const start = async () => {
    if (startGate.disabled || !chosenAgent || busy || unlocking) return
    setBusy(true)
    setError(null)
    working.current = true
    let sending = false
    try {
      const key = await sessionFor(chosenAgent)
      // Before the message, or its turn would run on another model; a route
      // the gateway refuses stops here with the reason.
      if (route !== (ahead?.route ?? AUTO_ROUTE)) {
        await applyRoute(rpc, key, route)
        setCreated({ key, agent: chosenAgent, route })
      }
      const payload = await attachments.normalizeForSend(text, false)
      const message = payload?.text.trim() || t('webChat.attachmentsPrompt')
      sending = true
      const idempotencyKey = newIdempotencyKey()
      const files = payload?.attachments.length
        ? { attachments: payload.attachments.map(outgoingAttachment), displayText: text.trim() }
        : null
      const sent = await rpc.call<{ task_id?: unknown } | undefined>('chat.send', {
        sessionKey: key,
        message,
        idempotency_key: idempotencyKey,
        ...files,
      })
      handOver({
        sessionKey: key,
        text: files?.displayText ?? message,
        attachments: files?.attachments,
        idempotencyKey,
        runId: typeof sent?.task_id === 'string' ? sent.task_id : undefined,
        at: Date.now(),
      })
      emptyKey.current = null
      setCreated(null)
      navigate(sessionKeyToPath(key), { state: CREATED })
    } catch (e) {
      // Only an answer from the gateway says the message was refused: a send
      // lost with the connection may have arrived, so its session is kept.
      if (sending && !(e instanceof RpcError)) emptyKey.current = null
      // The draft and attachments are still in place: nothing was cleared.
      setError(t('webChat.newFailed', { message: errorMessage(e) }))
    } finally {
      setBusy(false)
      settle()
    }
  }

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    const action = composerEnterAction(
      {
        key: e.key,
        shiftKey: e.shiftKey,
        ctrlKey: e.ctrlKey,
        metaKey: e.metaKey,
        altKey: e.altKey,
        isComposing: e.nativeEvent.isComposing,
        keyCode: e.keyCode,
      },
      sendShortcut,
      touch,
    )
    if (action === 'send') {
      e.preventDefault()
      void start()
    }
  }

  // A starter suggestion fills the composer (it does not send) and focuses it.
  const fill = (prompt: string) => {
    setText(prompt)
    requestAnimationFrame(() => {
      const el = textarea.current
      if (!el) return
      el.focus()
      el.setSelectionRange(prompt.length, prompt.length)
    })
  }

  // Files dragged anywhere over the stage: the card lights up as the drop zone.
  const onDragOver = (e: DragEvent<HTMLDivElement>) => {
    if (!e.dataTransfer.types.includes('Files')) return
    e.preventDefault()
    if (!dragging) setDragging(true)
  }
  const onDrop = (e: DragEvent<HTMLDivElement>) => {
    setDragging(false)
    if (!e.dataTransfer.files.length) return
    e.preventDefault()
    attachments.addFiles(e.dataTransfer.files)
  }

  return (
    <div
      className="chat-stage"
      onDragOver={onDragOver}
      onDragLeave={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false)
      }}
      onDrop={onDrop}
    >
      <StageBackdrop />
      <div className="stage-inner stage-enter">
        <StageHeading />
        <StageMascot />
        <div className="flex w-full flex-col items-center gap-3">
          {listError ? (
            <ErrorState
              title={t('webChat.newAgentsFailed')}
              message={errorMessage(listError)}
              retrying={agents.isFetching}
              onRetry={() => {
                if (agents.isError) void agents.refetch()
              }}
              className="w-full"
            />
          ) : null}
          <div
            className="chat-composer w-full"
            data-size="hero"
            data-dragging={dragging || undefined}
          >
            {dragging ? (
              <div className="chat-dropzone" aria-hidden>
                <Paperclip className="size-4" />
                {t('webChat.stageDrop')}
              </div>
            ) : null}
            <AttachmentTray
              attachments={attachments.attachments}
              rejection={attachments.rejection}
              onRemove={attachments.remove}
            />
            {take ? (
              <VoiceWave analyser={take.analyser} startedAt={take.startedAt} height={waveHeight} />
            ) : null}
            <div ref={field} className="chat-composer-field" hidden={Boolean(take)}>
              <Sparkles className="chat-composer-glyph" aria-hidden />
              <textarea
                ref={textarea}
                data-composer-input
                aria-label={t('webChat.newPrompt')}
                placeholder={
                  !loading && !chosenAgent
                    ? t('webChat.newPlaceholderNoAgent')
                    : t('webChat.newPlaceholder')
                }
                rows={3}
                value={text}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={onKeyDown}
                onPaste={(e) => {
                  const files = [...(e.clipboardData?.files ?? [])]
                  if (files.length) {
                    e.preventDefault()
                    attachments.addFiles(files)
                  }
                }}
                enterKeyHint={touch ? 'enter' : 'send'}
                className="chat-composer-input max-md:text-base touch:text-base"
              />
            </div>
            <div className="chat-toolbar">
              <ToolbarButton
                icon={<Paperclip aria-hidden />}
                label={t('webChat.attach')}
                collapse
                onClick={() => fileInput.current?.click()}
              />
              <AgentSwitcher
                variant="composer"
                current={chosenAgent}
                loading={loading}
                onPick={chooseAgent}
                disabled={unlocking}
              />
              <NewSessionRoute value={route} disabled={loading || busy} onChange={setRoute} />
              <NewSessionUnlock
                agentId={loading ? null : chosenAgent}
                sessionKey={createdKey}
                busy={unlocking || busy}
                onUnlock={() => void unlockFirst()}
              />
              <span className="min-w-0 flex-1" />
              <VoiceControls voice={voice} />
              <SendButton
                mode="send"
                size="lg"
                label={busy ? t('webChat.newStarting') : t('webChat.newStart')}
                busy={busy}
                disabled={startGate.disabled || busy || unlocking}
                reason={startGate.reason}
                reasonId={reasonId}
                reasonDisplay="external"
                onClick={() => void start()}
              />
            </div>
          </div>
          {startGate.reason ? (
            <p
              id={reasonId}
              data-tone="warn"
              className={quietReason ? 'sr-only' : 'stage-note anim-enter'}
            >
              {quietReason ? null : <AlertCircle aria-hidden />}
              {startGate.reason}
            </p>
          ) : null}
          {error ? (
            <p role="alert" data-tone="danger" className="stage-note anim-enter">
              <AlertCircle aria-hidden />
              {error}
            </p>
          ) : null}
        </div>
        <div role="group" aria-label={t('webChat.newSuggestions')} className="stage-suggestions">
          {SUGGESTIONS.map(({ icon: Icon, label, prompt }) => (
            <button
              key={label}
              type="button"
              className="press btn-soft stage-suggestion target"
              // The prompt ends where the user carries on typing.
              onClick={() => fill(`${t(prompt)} `)}
            >
              <Icon aria-hidden />
              {t(label)}
            </button>
          ))}
        </div>
      </div>
      <input
        ref={fileInput}
        type="file"
        multiple
        hidden
        onChange={(e) => {
          if (e.target.files) attachments.addFiles(e.target.files)
          e.target.value = ''
        }}
      />
    </div>
  )
}
