import { useFilePreview } from '@/lib/workspace-files-view'
import { apiUrl } from '@/lib/api-origin'
import {
  ancestors,
  baseName,
  failureKind,
  formatBytes,
  formatModified,
  relativeLinkTarget,
  TEXT_PREVIEW_BYTES,
  type FailureKind,
  type FileEntry,
  type ReadResult,
} from '@/lib/workspace-files'
import {
  ChevronLeft,
  CodeXml,
  Copy,
  Download,
  Eye,
  FileQuestionMark,
  FileText,
  FileWarning,
  FileX,
  FolderRoot,
  Link,
  Link2Off,
  Lock,
  RotateCw,
  Scissors,
  TriangleAlert,
  type LucideIcon,
} from 'lucide-react'
import {
  lazy,
  Suspense,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type MouseEvent,
  type ReactNode,
  type Ref,
} from 'react'
import { toast } from 'sonner'
import { Button } from '~/components/ui/button'
import { t } from '~/i18n'
import { saveBlob } from '~/views/flows/files'
import { IconButton, Note, Seg, StateScreen, Wait } from '~/views/workspace/parts'
import {
  crumbCollapse,
  crumbFloor,
  FAILURE_BODY,
  FAILURE_TITLE,
  FILE_CRUMB_MIN,
  FOLDER_CRUMB_MIN,
  modifiedShort,
  type CrumbCollapse,
} from './logic'
import { highlightCode, renderMarkdown } from './render'
import { fill } from './text'

// pdf.js is a megabyte of parser: loaded the first time a PDF is opened.
const PdfView = lazy(() => import('./PdfView'))

export type MarkdownMode = 'rendered' | 'source'

export interface FilePreviewProps {
  agentId: string
  path: string
  /** The row as its folder listed it, when known: its kind decides read or ticket up front. */
  entry: FileEntry | undefined
  /** Two panes: no Back, the root crumb shows. */
  split: boolean
  markdownMode: MarkdownMode
  onMarkdownMode(mode: MarkdownMode): void
  /** Back to the tree (one pane). */
  onBack(): void
  /** Show a folder in the tree: a breadcrumb. `''` is the root. */
  onShowFolder(path: string): void
  /** Open a workspace path a relative Markdown link points at. */
  onOpenLink(path: string): void
  /** The clock "Today" is read against (the tab's own tick). */
  now: number
  /** The scrolling body, for the view to focus after a reveal. */
  bodyRef?: Ref<HTMLDivElement>
}

const REFUSAL_ICON: Partial<Record<FailureKind, LucideIcon>> = {
  denied: Lock,
  unsafe: Link2Off,
  not_found: FileX,
  too_large: FileWarning,
  unsupported: FileQuestionMark,
}

function copy(text: string, done: string) {
  const clip = navigator.clipboard?.writeText(text)
  if (!clip) {
    toast.error(t('files.copyFailed'))
    return
  }
  clip.then(
    () => toast.success(done),
    () => toast.error(t('files.copyFailed')),
  )
}

/** The selected file: where it is, what it is, what can be done with it, then its content. */
export function FilePreview({ bodyRef, ...props }: FilePreviewProps) {
  const { agentId, path } = props
  const preview = useFilePreview(agentId, path, props.entry)
  const { result, ticket, byTicket, kind } = preview
  const [imageFailed, setImageFailed] = useState(false)
  const [downloading, setDownloading] = useState(false)

  const name = baseName(path)
  const hasText = !byTicket && result?.previewable === true
  const truncated = hasText && result?.truncated === true
  const meta = [
    formatBytes(preview.size),
    modifiedShort(preview.mtimeMs, props.now, t('files.modified.today')),
  ]
    .filter(Boolean)
    .join(' · ')
  const metaTitle = preview.mtimeMs
    ? fill(t('files.age.title'), { when: formatModified(preview.mtimeMs) })
    : undefined

  const refresh = () => {
    setImageFailed(false)
    preview.refresh()
  }

  // Download: the bytes from a ticket for images and PDFs, the text from
  // memory when it was read whole; off with a reason otherwise.
  let downloadOff: string | undefined
  // The read is still out: nothing is known yet, so the control waits.
  const downloadPending = !byTicket && !result && !preview.failure
  if (truncated) {
    downloadOff = fill(t('files.download.offTruncated'), {
      size: formatBytes(TEXT_PREVIEW_BYTES),
    })
  } else if (!byTicket && !downloadPending && preview.completeText === null) {
    downloadOff = t('files.download.offBinary')
  }

  const download = async () => {
    setDownloading(true)
    const fileName = ticket.data?.name || name
    try {
      if (byTicket) {
        // The current download ticket while it is good, else a new one (the
        // rule is the hook's): a file left open for minutes holds an expired
        // URL, and a ticket a download failed on is dead.
        const ready = await preview.downloadTicket()
        const response = await fetch(apiUrl(ready.url), { credentials: 'omit' }).catch(
          (error: unknown) => {
            preview.ticketFailed(ready)
            throw error
          },
        )
        if (!response.ok) {
          preview.ticketFailed(ready)
          throw new Error(`HTTP ${response.status}`)
        }
        saveBlob(await response.blob(), ready.name || name)
      } else if (preview.completeText !== null) {
        saveBlob(new Blob([preview.completeText], { type: 'text/plain;charset=utf-8' }), name)
      }
    } catch {
      toast.error(fill(t('files.download.failed'), { name: fileName }))
    } finally {
      setDownloading(false)
    }
  }

  let body: ReactNode
  const failure = preview.failure
  if (failure) {
    body = <Failure kind={failureKind(failure)} error={failure} onRetry={refresh} />
  } else if (byTicket) {
    if (!ticket.data) body = <Wait label={t('files.loading')} />
    else if (kind === 'image' || ticket.data.kind === 'image') {
      body = imageFailed ? (
        <StateScreen
          icon={TriangleAlert}
          tone="danger"
          title={t('files.error.failed.title')}
          body={t('files.image.failed')}
          actions={<Button onClick={refresh}>{t('files.retry')}</Button>}
        />
      ) : (
        <div className="files-image">
          {/* Always an <img>: an SVG shown this way cannot run script or load anything. */}
          <img
            src={apiUrl(ticket.data.url)}
            alt={name}
            draggable={false}
            onError={() => setImageFailed(true)}
          />
        </div>
      )
    } else {
      body = (
        <Suspense fallback={<Wait label={t('files.loading')} />}>
          {/* Keyed by URL: a renewed ticket starts the viewer over. */}
          <PdfView key={ticket.data.url} url={apiUrl(ticket.data.url)} />
        </Suspense>
      )
    }
  } else if (!result) {
    body = <Wait label={t('files.loading')} />
  } else if (!result.previewable) {
    body = (
      <StateScreen
        icon={FileQuestionMark}
        title={t('files.binary.title')}
        body={t('files.binary.body')}
      />
    )
  } else if (result.content === '' && !result.truncated) {
    // Nothing to draw: say so rather than show a blank preview.
    body = <StateScreen icon={FileText} title={t('files.emptyFile')} />
  } else {
    body = (
      <TextView read={result} path={path} mode={props.markdownMode} onOpenLink={props.onOpenLink} />
    )
  }

  return (
    <>
      <header className="files-head">
        {props.split ? null : (
          <IconButton
            className="files-head__back"
            icon={ChevronLeft}
            label={t('files.back')}
            onClick={props.onBack}
          />
        )}
        <Crumbs path={path} name={name} onShowFolder={props.onShowFolder} />
        <p className="files-head__meta" title={metaTitle}>
          {meta}
        </p>
        <div className="files-head__actions">
          {hasText && kind === 'markdown' ? (
            <Seg
              label={t('files.view.label')}
              labels="auto"
              value={props.markdownMode}
              onChange={props.onMarkdownMode}
              options={[
                { value: 'rendered', label: t('files.view.rendered'), icon: Eye },
                { value: 'source', label: t('files.view.source'), icon: CodeXml },
              ]}
            />
          ) : null}
          <IconButton
            icon={Link}
            label={t('files.copyPath')}
            onClick={() => copy(path, t('files.copied.path'))}
          />
          {hasText && result ? (
            <IconButton
              icon={Copy}
              label={t('files.copyContents')}
              onClick={() => copy(result.content, t('files.copied.contents'))}
            />
          ) : null}
          <IconButton icon={RotateCw} label={t('files.reload')} onClick={refresh} />
          <IconButton
            icon={Download}
            label={t('files.download')}
            offReason={downloadOff}
            busy={downloading || downloadPending}
            onClick={() => void download()}
          />
        </div>
      </header>
      {truncated && result ? (
        <Note
          icon={Scissors}
          text={fill(t('files.text.truncated'), {
            shown: formatBytes(Math.min(TEXT_PREVIEW_BYTES, result.size)),
            size: formatBytes(result.size),
          })}
        />
      ) : null}
      {/* A region, so its name (the file's) is read when a reveal focuses it. */}
      <div
        ref={bodyRef}
        className="files-preview__body"
        data-selectable
        tabIndex={0}
        role="region"
        aria-label={name}
      >
        {body}
      </div>
    </>
  )
}

/** One separator between two crumbs (`li + li::before`: 10 px, −1 px each side). */
const CRUMB_CHEVRON = 8

/**
 * Where the file is: the root, its folders, then the file. Folders shrink
 * first, each with its own ellipsis but never below a few letters; when
 * they still do not fit, the middle ones collapse into one "…" crumb that
 * shows the nearest of them in the tree. Widths are measured from a hidden
 * copy of the trail at natural size; before layout nothing collapses.
 */
function Crumbs({
  path,
  name,
  onShowFolder,
}: {
  path: string
  name: string
  onShowFolder(path: string): void
}) {
  const folders = ancestors(path)
  const nav = useRef<HTMLElement>(null)
  const measure = useRef<HTMLDivElement>(null)
  const [fit, setFit] = useState<{ hidden: CrumbCollapse | null; widths: number[]; file: number }>({
    hidden: null,
    widths: [],
    file: 0,
  })
  const key = folders.join('/') + '|' + name

  useLayoutEffect(() => {
    const el = nav.current
    const copy = measure.current
    if (!el || !copy) return
    const update = () => {
      const width = (node: Element | null | undefined) => node?.getBoundingClientRect().width ?? 0
      const widths = Array.from(copy.querySelectorAll('[data-crumb="folder"]'), width)
      const file = width(copy.querySelector('[data-crumb="file"]'))
      const hidden = crumbCollapse({
        available: el.getBoundingClientRect().width,
        root: width(el.querySelector('li[data-root-item]')),
        folders: widths,
        file,
        chevron: CRUMB_CHEVRON,
        more: width(copy.querySelector('[data-crumb="more"]')),
      })
      setFit((was) =>
        was.hidden?.from === hidden?.from &&
        was.hidden?.to === hidden?.to &&
        was.file === file &&
        was.widths.join() === widths.join()
          ? was
          : { hidden, widths, file },
      )
    }
    update()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(update)
    observer.observe(el)
    return () => observer.disconnect()
  }, [key])

  const hidden = fit.hidden && fit.hidden.to <= folders.length ? fit.hidden : null
  // A crumb never narrows below a few letters (or its own width, if less).
  // Set on the item, not the crumb: the item's min-width is what lets it
  // shrink below its text and stops it at the floor (files.css).
  const least = (natural: number | undefined, min: number) => {
    const floor = crumbFloor(natural, min)
    return floor === null ? undefined : ({ '--crumb-min': `${floor}px` } as CSSProperties)
  }
  const nearestHidden = hidden ? folders[hidden.to - 1] : undefined

  return (
    <nav className="files-crumbs" aria-label={t('files.breadcrumb')} ref={nav}>
      <ol>
        <li data-root-item>
          <button
            type="button"
            className="files-crumb"
            data-root
            aria-label={t('files.root')}
            title={t('files.root')}
            onClick={() => onShowFolder('')}
          >
            <FolderRoot size={14} strokeWidth={1.75} aria-hidden />
          </button>
        </li>
        {folders.map((folder, index) => {
          if (hidden && index >= hidden.from && index < hidden.to) {
            if (index !== hidden.from || !nearestHidden) return null
            return (
              <li key="more" data-more>
                <button
                  type="button"
                  className="files-crumb"
                  data-more
                  aria-label={nearestHidden}
                  title={nearestHidden}
                  onClick={() => onShowFolder(nearestHidden)}
                >
                  …
                </button>
              </li>
            )
          }
          return (
            <li key={folder} style={least(fit.widths[index], FOLDER_CRUMB_MIN)}>
              <button
                type="button"
                className="files-crumb"
                title={folder}
                onClick={() => onShowFolder(folder)}
              >
                {baseName(folder)}
              </button>
            </li>
          )
        })}
        <li style={least(fit.file, FILE_CRUMB_MIN)}>
          <span className="files-crumb" aria-current="page" title={path}>
            {name}
          </span>
        </li>
      </ol>
      {/* The trail at natural size, for measuring; never seen or read. */}
      <div className="files-crumbs__measure" aria-hidden="true" ref={measure}>
        {folders.map((folder) => (
          <span key={folder} className="files-crumb" data-crumb="folder">
            {baseName(folder)}
          </span>
        ))}
        <span className="files-crumb" data-crumb="more">
          …
        </span>
        <span className="files-crumb" data-crumb="file">
          {name}
        </span>
      </div>
    </nav>
  )
}

function Failure({ kind, error, onRetry }: { kind: FailureKind; error: Error; onRetry(): void }) {
  const retry =
    kind === 'failed' || kind === 'not_found' ? (
      <Button onClick={onRetry}>{t('files.retry')}</Button>
    ) : undefined
  const refusal = REFUSAL_ICON[kind]
  if (refusal) {
    return (
      <StateScreen
        icon={refusal}
        title={t(FAILURE_TITLE[kind])}
        body={t(FAILURE_BODY[kind])}
        actions={retry}
      />
    )
  }
  return (
    <StateScreen
      icon={TriangleAlert}
      tone="danger"
      title={t(FAILURE_TITLE[kind])}
      body={t(FAILURE_BODY[kind])}
      detail={kind === 'failed' ? error.message || undefined : undefined}
      actions={retry}
    />
  )
}

/** Lines `1\n2\n3…` for the gutter: one text node however long the file. */
function gutter(text: string): string {
  let count = text.split('\n').length
  if (text.endsWith('\n')) count -= 1
  return Array.from({ length: Math.max(1, count) }, (_, i) => i + 1).join('\n')
}

function TextView({
  read,
  path,
  mode,
  onOpenLink,
}: {
  read: ReadResult
  path: string
  mode: MarkdownMode
  onOpenLink(path: string): void
}) {
  const rendered = read.kind === 'markdown' && mode === 'rendered'
  const plain = read.kind === 'text'
  const html = useMemo(() => {
    if (rendered) {
      return renderMarkdown(
        read.content,
        { remoteImage: t('files.md.remoteImage'), localImage: t('files.md.localImage') },
        { docPath: path },
      )
    }
    if (plain) return ''
    return highlightCode(read.content, read.kind === 'markdown' ? 'markdown' : read.language)
  }, [rendered, plain, read.content, read.kind, read.language, path])
  const lines = useMemo(
    () => (rendered || plain ? '' : gutter(read.content)),
    [rendered, plain, read.content],
  )

  if (rendered) {
    // A link to another workspace file opens it here; a web link opens
    // outside the app (target=_blank, handled by the main process); anything
    // else never navigates the window.
    const onClick = (event: MouseEvent<HTMLElement>) => {
      const anchor = (event.target as HTMLElement).closest('a')
      if (!anchor) return
      const href = anchor.getAttribute('href') ?? ''
      if (/^(https?:|mailto:)/i.test(href)) return
      event.preventDefault()
      const target = relativeLinkTarget(path, href)
      if (target !== null) onOpenLink(target)
    }
    return (
      // Sanitized by renderMarkdown: its last step is the sanitizer. The
      // click handler only catches activations of the links inside it.
      <article className="files-md" onClick={onClick} dangerouslySetInnerHTML={{ __html: html }} />
    )
  }
  if (plain) return <pre className="files-text">{read.content}</pre>
  return (
    <div className="files-code">
      <pre className="files-code__gutter" aria-hidden>
        {lines}
      </pre>
      <pre className="files-code__src">
        {/* highlight.js output: escaped text in its own class-only spans. */}
        <code className="hljs" dangerouslySetInnerHTML={{ __html: html }} />
      </pre>
    </div>
  )
}
