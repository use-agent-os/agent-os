import './files.css'
import { FILES_TOOL_METHODS, toolAvailable, useGatewayMethods } from '@/lib/gateway-methods'
import {
  filesPanes,
  filesViewKey,
  revealHandled,
  SPLIT_MIN_WIDTH,
  useFilesView,
  type FilesReveal,
} from '@/lib/workspace-files-view'
import {
  CircleArrowUp,
  FileSearch,
  FolderOpen,
  FolderPlus,
  RefreshCw,
  Search,
  TriangleAlert,
  Unplug,
  X,
} from 'lucide-react'
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
  type RefObject,
} from 'react'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'
import { useNow } from '~/lib/use-now'
import { useGateway } from '~/stores/gateway'
import { useUi } from '~/stores/ui'
import { IconButton, StateScreen } from '~/views/workspace/parts'
import { FilePreview, type MarkdownMode } from './FilePreview'
import { FileTree } from './FileTree'
import { FAILURE_BODY, FAILURE_TITLE } from './logic'

export interface FilesViewProps {
  /** The session the panel is bound to; null where no conversation is open. */
  sessionKey: string | null
  /** Whose workspace is shown. */
  agentId: string
  /** The Files tab is the selected tab of an open panel. */
  active: boolean
  /** A one-shot request to show a path, from a tool row. */
  reveal: FilesReveal | null
}

/** How often file ages are re-read while the tab is in front. */
export const AGE_TICK_MS = 30_000
/** How long a row a reveal landed on keeps its arrival tint. */
const REVEAL_FLASH_MS = 900

/**
 * Reveal requests already turned into a view change. A request lives in the
 * panel's store after it was handled; remounting the tab (the panel closed
 * and opened again) must not replay it over what the user did since.
 */
const handledReveals = new WeakSet<FilesReveal>()

/** A reveal and the view it was asked of: a request never lands in another agent's tree. */
interface PendingReveal {
  reveal: FilesReveal
  viewKey: string
}

/**
 * The workspace panel's Files tab: the bound agent's workspace as a lazy
 * tree beside (or in front of) the selected file. Read-only. It renders
 * `.files` as the only child of its pane and draws no chrome of its own.
 *
 * Gating: with the gateway off it shows the offline state; when the gateway
 * lists its methods and Files is not among them it shows "update the
 * engine" and makes no request. A gateway that does not list them is tried,
 * and the same state follows a METHOD_NOT_FOUND.
 */
export function FilesView({ sessionKey, agentId, active, reveal }: FilesViewProps) {
  const gatewayState = useGateway((s) => s.status.state)
  const methods = useGatewayMethods()
  const viewKey = filesViewKey(sessionKey, agentId)

  // Tool-row reveals and Markdown links feed one stream of requests with
  // nonces of this view's own, so the two can never be mistaken for each other.
  const counter = useRef(0)
  const [pending, setPending] = useState<PendingReveal | null>(null)
  const request = useCallback((path: string, key: string) => {
    counter.current += 1
    setPending({ reveal: { path, nonce: counter.current }, viewKey: key })
  }, [])
  useEffect(() => {
    if (!reveal || handledReveals.has(reveal)) return
    handledReveals.add(reveal)
    request(reveal.path, viewKey)
  }, [reveal, viewKey, request])
  const openLink = useCallback((path: string) => request(path, viewKey), [request, viewKey])
  // The request lasts until a view shows it; a view mounted again later (this
  // session after another, the gateway back) is not handed it a second time.
  const live =
    pending && pending.viewKey === viewKey && !revealHandled(pending.reveal) ? pending.reveal : null

  if (gatewayState !== 'running') {
    return (
      <div className="files" data-mode="tree">
        <StateScreen
          icon={Unplug}
          title={
            gatewayState === 'starting'
              ? t('chat.waitingGateway')
              : t(`gateway.state.${gatewayState}`)
          }
          body={t('files.offline.body')}
        />
      </div>
    )
  }
  if (!toolAvailable({ methods: FILES_TOOL_METHODS }, methods)) {
    return (
      <div className="files" data-mode="tree">
        <Outdated />
      </div>
    )
  }
  return (
    <FilesBrowser
      // A new session or agent starts from its own view: nothing local
      // (the shown folder, a pending focus) carries over.
      key={viewKey}
      viewKey={viewKey}
      agentId={agentId}
      active={active}
      reveal={live}
      onOpenLink={openLink}
    />
  )
}

function Outdated() {
  return (
    <StateScreen
      icon={CircleArrowUp}
      title={t(FAILURE_TITLE.outdated)}
      body={t(FAILURE_BODY.outdated)}
      actions={
        <Button onClick={() => useUi.getState().openSettings('about')}>
          {t('workspace.openSettings')}
        </Button>
      }
    />
  )
}

/** The element's own width, kept current: the tab decides one pane or two by it. */
function useWidth(ref: RefObject<HTMLElement | null>): number {
  const [width, setWidth] = useState(0)
  useLayoutEffect(() => {
    const element = ref.current
    if (!element) return
    const measure = () => setWidth(element.getBoundingClientRect().width)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    return () => observer.disconnect()
  }, [ref])
  return width
}

/** A value for a quoted attribute selector. */
function cssString(value: string): string {
  return typeof CSS !== 'undefined' && CSS.escape
    ? CSS.escape(value)
    : value.replace(/["\\]/g, '\\$&')
}

interface FocusRequest {
  /** A folder's row, or the preview body once the file is showing. */
  target: 'row' | 'body'
  path: string
}

function FilesBrowser({
  viewKey,
  agentId,
  active,
  reveal,
  onOpenLink,
}: {
  viewKey: string
  agentId: string
  active: boolean
  reveal: FilesReveal | null
  onOpenLink(path: string): void
}) {
  const box = useRef<HTMLDivElement>(null)
  const body = useRef<HTMLDivElement>(null)
  const width = useWidth(box)
  const split = width >= SPLIT_MIN_WIDTH
  const now = useNow(active ? AGE_TICK_MS : 0)
  const [markdownMode, setMarkdownMode] = useState<MarkdownMode>('rendered')
  // The folder a reveal or a breadcrumb showed, and the row that just answered one.
  const [current, setCurrent] = useState<string | null>(null)
  const [flash, setFlash] = useState<{ path: string; at: number } | null>(null)
  const scrollTo = useRef<string | null>(null)
  const focusTo = useRef<FocusRequest | null>(null)

  // A new reveal: the row it lands on answers, the old shown folder rests.
  const [seenReveal, setSeenReveal] = useState<FilesReveal | null>(null)
  if (reveal !== seenReveal) {
    setSeenReveal(reveal)
    if (reveal) {
      setCurrent(null)
      setFlash({ path: reveal.path, at: reveal.nonce })
    }
  }
  // Declared before the view hook: a folder reveal's own callback (below)
  // runs in the hook's effect and must have the last word over this one.
  useEffect(() => {
    if (!reveal) return
    scrollTo.current = reveal.path
    focusTo.current = { target: 'body', path: reveal.path }
  }, [reveal])

  const onFolderShown = useCallback((path: string) => {
    setCurrent(path)
    setFlash({ path, at: Date.now() })
    scrollTo.current = path
    focusTo.current = { target: 'row', path }
  }, [])
  const files = useFilesView(viewKey, agentId, reveal, { onFolderShown })
  const { view, root } = files

  // A new selection ends the resting tint of a revealed folder.
  const [seenSelected, setSeenSelected] = useState(view.selected)
  if (seenSelected !== view.selected) {
    setSeenSelected(view.selected)
    setCurrent(null)
  }

  useEffect(() => {
    if (!flash) return
    const id = window.setTimeout(() => setFlash(null), REVEAL_FLASH_MS)
    return () => window.clearTimeout(id)
  }, [flash])

  // Rows arrive as their folders load: keep trying until the row is drawn.
  useEffect(() => {
    const rowOf = (path: string) =>
      box.current?.querySelector<HTMLElement>(`[data-tree-row][data-path="${cssString(path)}"]`)
    if (scrollTo.current !== null) {
      const row = rowOf(scrollTo.current)
      if (row) {
        row.scrollIntoView?.({ block: 'nearest' })
        scrollTo.current = null
      }
    }
    const want = focusTo.current
    if (!want || !active) return
    if (want.target === 'row') {
      const row = rowOf(want.path)
      if (row) {
        row.focus()
        focusTo.current = null
      }
    } else if (view.selected === want.path && body.current) {
      body.current.focus({ preventScroll: true })
      focusTo.current = null
    }
  })

  // In one pane the tree (and the focused row) goes away: focus follows the file.
  const openFile = useCallback(
    (entry: { path: string }) => {
      files.openFile(entry)
      if (!split) focusTo.current = { target: 'body', path: entry.path }
    },
    [files, split],
  )

  const back = useCallback(() => {
    files.showTree()
    if (view.selected) {
      scrollTo.current = view.selected
      focusTo.current = { target: 'row', path: view.selected }
    }
  }, [files, view.selected])

  let content: ReactNode
  if (files.rootPhase === 'outdated') content = <Outdated />
  else if (files.rootPhase === 'error') {
    content = (
      <StateScreen
        icon={TriangleAlert}
        tone="danger"
        title={t(FAILURE_TITLE[files.rootFailure ?? 'failed'])}
        body={t(FAILURE_BODY[files.rootFailure ?? 'failed'])}
        detail={files.rootFailure === 'failed' ? root.error?.message || undefined : undefined}
        actions={<Button onClick={() => void root.refetch()}>{t('files.retry')}</Button>}
      />
    )
  } else if (files.rootPhase === 'missing') {
    content = (
      <StateScreen
        icon={FolderPlus}
        title={t('files.missing.title')}
        body={t('files.missing.body')}
      />
    )
  } else if (files.rootPhase === 'empty') {
    content = (
      <StateScreen icon={FolderOpen} title={t('files.empty.title')} body={t('files.empty.body')} />
    )
  }

  const { showTree, showViewer } = filesPanes({
    split,
    mode: view.mode,
    selectedIsFile: files.selectedIsFile,
  })

  if (content) {
    return (
      <div ref={box} className="files" data-mode="tree">
        {content}
      </div>
    )
  }

  return (
    <div
      ref={box}
      className="files"
      data-mode={showViewer && !showTree ? 'file' : 'tree'}
      data-split={split ? 'true' : undefined}
    >
      {showTree ? (
        <section className="files-tree">
          <div className="files-tree__head">
            <label className="mac-search app-no-drag">
              <Search size={14} strokeWidth={1.75} aria-hidden />
              <input
                type="search"
                placeholder={t('files.filter')}
                aria-label={t('files.filter')}
                autoComplete="off"
                spellCheck={false}
                value={view.query}
                onChange={(e) => files.setQuery(e.target.value)}
                onKeyDown={(e) => {
                  // The first Escape clears the filter; the next is the panel's.
                  if (e.key === 'Escape' && view.query) {
                    e.preventDefault()
                    e.stopPropagation()
                    files.setQuery('')
                  }
                }}
              />
              {view.query ? (
                <button
                  type="button"
                  className="files-tree__clear"
                  aria-label={t('files.filter.clear')}
                  title={t('files.filter.clear')}
                  onClick={() => files.setQuery('')}
                >
                  <X size={12} strokeWidth={2} aria-hidden />
                </button>
              ) : null}
            </label>
            <IconButton icon={RefreshCw} label={t('files.refresh')} onClick={files.refresh} />
          </div>
          <FileTree
            agentId={agentId}
            query={view.query}
            expanded={files.expanded}
            selected={view.selected}
            current={current}
            revealed={flash?.path ?? null}
            now={now}
            onToggle={files.toggle}
            onOpen={openFile}
          />
        </section>
      ) : null}
      {showViewer && view.selected ? (
        <section className="files-preview">
          <FilePreview
            key={view.selected}
            agentId={agentId}
            path={view.selected}
            entry={files.selectedEntry}
            split={split}
            markdownMode={markdownMode}
            onMarkdownMode={setMarkdownMode}
            onBack={back}
            onShowFolder={(path) => files.showPath(path, 'directory')}
            onOpenLink={onOpenLink}
            bodyRef={body}
          />
        </section>
      ) : split ? (
        <section className="files-preview">
          <StateScreen
            icon={FileSearch}
            title={t('files.pick.title')}
            body={t('files.pick.body')}
          />
        </section>
      ) : null}
    </div>
  )
}
