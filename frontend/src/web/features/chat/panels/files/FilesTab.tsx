import { FolderOpen, FolderX, RefreshCw, Search, X } from 'lucide-react'
import { useCallback, useRef } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webCommon'
import '@/i18n/en/webPanel'
import { cn } from '@/lib/utils'
import { filesPanes, filesViewKey, SPLIT_MIN_WIDTH, useFilesView } from '@/lib/workspace-files-view'
import { EmptyState, ErrorState, Skeleton } from '@/web/components/ui/states'
import { SimpleTooltip } from '@/web/components/ui/tooltip'
import '@/web/styles/workspace-panel.css'
import { useElementSize } from '../hooks'
import { usePanels } from '../panel-store'
import type { ToolTabProps } from '../registry'
import { failureCopy } from './copy'
import { FileTree } from './FileTree'
import { FileViewer } from './FileViewer'

/** A value for a quoted attribute selector. */
function cssString(value: string): string {
  return typeof CSS !== 'undefined' && CSS.escape
    ? CSS.escape(value)
    : value.replace(/["\\]/g, '\\$&')
}

function TreeSkeleton() {
  return (
    <div className="flex flex-col gap-2.5 px-4 py-3" aria-hidden>
      {[70, 54, 62, 48, 66, 40].map((width, i) => (
        <Skeleton key={i} className="h-4" style={{ width: `${width}%` }} />
      ))}
    </div>
  )
}

/**
 * The Files tab: the session agent's workspace as a lazy tree with a filter,
 * and the selected file beside it (or in front of it when the panel is
 * narrow). Read-only; what the gateway hides (credentials, keys, internal
 * state, links) never appears.
 */
export function FilesTab({ sessionKey, agentId }: ToolTabProps) {
  const reveal = usePanels((s) => s.reveal)
  const box = useRef<HTMLDivElement>(null)
  // A folder shown on request (a breadcrumb, a reveal): bring its row into view.
  const onFolderShown = useCallback((path: string) => {
    requestAnimationFrame(() => {
      const row = box.current?.querySelector<HTMLElement>(
        `[role="treeitem"][data-path="${cssString(path)}"]`,
      )
      row?.scrollIntoView?.({ block: 'nearest' })
      row?.focus()
    })
  }, [])
  const files = useFilesView(filesViewKey(sessionKey, agentId), agentId, reveal, {
    onFolderShown,
  })
  const { view, root } = files
  const { width } = useElementSize(box)
  const split = width >= SPLIT_MIN_WIDTH

  let tree: React.ReactNode
  if (files.rootPhase === 'loading') tree = <TreeSkeleton />
  else if (files.rootPhase === 'outdated') {
    const copy = failureCopy(root.error)
    tree = (
      <div className="ws-state">
        <EmptyState size="sm" icon={<FolderX />} title={copy.title} description={copy.body} />
      </div>
    )
  } else if (files.rootPhase === 'error') {
    const copy = failureCopy(root.error)
    tree = (
      <div className="p-3">
        <ErrorState
          title={copy.title}
          message={copy.body}
          onRetry={() => void root.refetch()}
          retrying={root.isFetching}
        />
      </div>
    )
  } else if (files.rootPhase === 'missing' || files.rootPhase === 'empty') {
    const exists = files.rootPhase === 'empty'
    tree = (
      <div className="ws-state">
        <EmptyState
          size="sm"
          icon={<FolderOpen />}
          title={exists ? t('webPanel.filesEmptyTitle') : t('webPanel.filesMissingTitle')}
          description={exists ? t('webPanel.filesEmptyBody') : t('webPanel.filesMissingBody')}
        />
      </div>
    )
  } else {
    tree = (
      <>
        <FileTree
          agentId={agentId}
          query={view.query}
          expanded={files.expanded}
          selected={view.selected}
          onToggle={files.toggle}
          onOpen={files.openFile}
        />
        {files.noMatches ? (
          <p className="ws-tree-empty">
            {t('webPanel.filesNoMatches', { query: view.query.trim() })}
          </p>
        ) : null}
      </>
    )
  }

  const { showTree, showViewer } = filesPanes({
    split,
    mode: view.mode,
    selectedIsFile: files.selectedIsFile,
  })

  return (
    <div ref={box} className={cn('ws-files', split && 'ws-files--split')}>
      {showTree ? (
        <div className="ws-files-tree">
          <div className="ws-toolbar">
            <div className="ws-field-wrap">
              <Search aria-hidden />
              <input
                type="search"
                value={view.query}
                onChange={(e) => files.setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Escape' && view.query) {
                    e.preventDefault()
                    files.setQuery('')
                  }
                }}
                aria-label={t('webPanel.filesFilter')}
                placeholder={t('webPanel.filesFilterPlaceholder')}
                className="ws-field"
              />
            </div>
            {view.query ? (
              <SimpleTooltip side="bottom" label={t('webPanel.filesClearFilter')}>
                <button
                  type="button"
                  aria-label={t('webPanel.filesClearFilter')}
                  onClick={() => files.setQuery('')}
                  className="ws-icon-button target"
                >
                  <X />
                </button>
              </SimpleTooltip>
            ) : null}
            <SimpleTooltip side="bottom" label={t('webPanel.filesRefresh')}>
              <button
                type="button"
                aria-label={t('webPanel.filesRefresh')}
                onClick={files.refresh}
                className={cn('ws-icon-button target', root.isFetching && 'ws-spinning')}
              >
                <RefreshCw />
              </button>
            </SimpleTooltip>
          </div>
          <div className="ws-files-scroll scroll-contained">{tree}</div>
        </div>
      ) : null}
      {showViewer && view.selected ? (
        <FileViewer
          key={view.selected}
          agentId={agentId}
          path={view.selected}
          entry={files.selectedEntry}
          narrow={!split}
          onBack={files.showTree}
          onRevealFolder={(path) => files.showPath(path, 'directory')}
          onOpenPath={(path) => usePanels.getState().revealFile(path)}
        />
      ) : split ? (
        <div className="ws-viewer ws-viewer--empty">
          <EmptyState size="sm" icon={<FolderOpen />} title={t('webPanel.filesSelect')} />
        </div>
      ) : null}
      {files.rootPhase === 'error' ? null : (
        <span className="sr-only" aria-live="polite">
          {root.isFetching && !root.isPending ? t('webPanel.filesLoading') : ''}
        </span>
      )}
    </div>
  )
}
