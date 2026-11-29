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
import { useUi } from '~/stores/ui'
import { OfflineScreen, useWorkspaceOffline } from '~/views/workspace/offline'
import { IconButton, StateScreen, Wait } from '~/views/workspace/parts'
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
  const offline = useWorkspaceOffline()
  const methods = useGatewayMethods()
  const viewKey = filesViewKey(sessionKey, agentId)

  // Two sources of requests: the panel's (a tool row's "Open in Files"),
  // taken as they are, and the Markdown links inside this view, numbered
  // downward from -1 so they never share a nonce with the panel's. Both are
  // derived while rendering, so a request is in place on the very render
  // that mounts the view: the file it replaces is never drawn (and read).
  const counter = useRef(0)
  const [pending, setPending] = useState<PendingReveal | null>(null)
  const openLink = useCallback(
    (path: string) => {
      counter.current -= 1
      setPending({ reveal: { path, nonce: counter.current }, viewKey })
    },
    [viewKey],
  )
  // A new request from the panel supersedes a link not shown yet.
  const [seenReveal, setSeenReveal] = useState(reveal)
  if (seenReveal !== reveal) {
    setSeenReveal(reveal)
    if (reveal) setPending(null)
  }
  // A request lasts until a view shows it; a view mounted again later (this
  // session after another, the gateway back, the panel reopened) is not
  // handed it a second time.
  const fromPanel = reveal && !revealHandled(reveal) ? reveal : null
  const fromLink =
    pending && pending.viewKey === viewKey && !revealHandled(pending.reveal) ? pending.reveal : null
  const live = fromPanel ?? fromLink

  if (offline) {
    return (
      <div className="files" data-mode="tree">
        <OfflineScreen reason={offline} />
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
  // The file whose preview is on screen, else null.
  const [drawn, setDrawn] = useState<string | null>(null)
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

  // One pane or two decides which panes exist: a pane that goes away takes
  // its focused control with it, and the browser leaves focus on the body.
  // `focused` is the control in the tab that has focus, from focus events:
  // set when focus enters one, null once focus is anywhere outside the tab
  // (another control, or the body after a blur). A removal moves focus
  // without an event, so after each commit a `focused` that is no longer in
  // the document is the control that commit took away. Only when that
  // commit was a flip, and focus has not landed on another control since,
  // does focus move to what is left: the file shown, else the tree's
  // selected row. A control that went away for another reason (Clear filter
  // once the filter is empty) is let go.
  const focused = useRef<HTMLElement | null>(null)
  useEffect(() => {
    const el = box.current
    if (!el) return
    const onFocusIn = (event: FocusEvent) => {
      const target = event.target
      focused.current = target instanceof HTMLElement && el.contains(target) ? target : null
    }
    const onFocusOut = (event: FocusEvent) => {
      const target = event.target
      if (event.relatedTarget !== null || !(target instanceof HTMLElement)) return
      // Focus left for nowhere: a blur, or a removal under way. A blurred
      // control is still in the document once the event is over.
      queueMicrotask(() => {
        if (focused.current === target && target.isConnected) focused.current = null
      })
    }
    document.addEventListener('focusin', onFocusIn, true)
    el.addEventListener('focusout', onFocusOut)
    return () => {
      document.removeEventListener('focusin', onFocusIn, true)
      el.removeEventListener('focusout', onFocusOut)
    }
  }, [])
  const lastSplit = useRef<boolean | null>(null)
  useLayoutEffect(() => {
    const flipped = lastSplit.current !== null && lastSplit.current !== split
    lastSplit.current = split
    const gone = focused.current
    if (!gone || gone.isConnected) return
    focused.current = null
    if (!flipped) return
    const active = document.activeElement
    if (active && active !== document.body) return
    const rows = box.current?.querySelectorAll<HTMLElement>('[data-tree-row]') ?? []
    const row =
      Array.from(rows).find((el) => el.getAttribute('aria-selected') === 'true') ?? rows[0]
    ;(body.current ?? row)?.focus({ preventScroll: true })
  })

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
  // A reveal on its way may replace the selected file: one not drawn yet
  // waits for it rather than be read for nothing. A preview already on
  // screen stays (its read is done, and a PDF keeps its pages and scroll);
  // the reveal replaces it, or not, once it lands.
  const previewing = !content && showViewer ? view.selected : null
  const waiting = previewing !== null && files.revealPending && drawn !== previewing
  const onScreen = waiting ? null : previewing
  if (drawn !== onScreen) setDrawn(onScreen)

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
      {waiting ? (
        // The selection may be about to change: the file it replaces is not read.
        <section className="files-preview">
          <Wait label={t('files.loading')} />
        </section>
      ) : showViewer && view.selected ? (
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
            now={now}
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
