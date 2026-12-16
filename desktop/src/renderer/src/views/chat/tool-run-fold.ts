import { useCallback, useEffect, useRef } from 'react'
import { t } from '~/i18n'

/**
 * Tool runs. The shared transcript draws every tool call as its own
 * `<details>` row, so a turn that runs a dozen commands stacks a dozen rows
 * before its answer. The desktop folds two or more consecutive rows into one
 * collapsed "N tool calls" row (the web console folds a turn's work the same
 * way); opening it shows the rows as they were. A skin over the shared DOM:
 * the renderer is untouched, and the fold follows it with a MutationObserver.
 */

export const TOOL_RUN_CLASS = 'chat-tool-run'
/** Fewer consecutive rows than this stay as they are. */
export const TOOL_RUN_MIN = 2

const ROW_CLASS = 'chat-tools-collapse'
const ACTIONS_CLASS = 'chat-tool-actions'
const MAX_ICONS = 3

function isToolRow(el: Element): boolean {
  return el.tagName === 'DETAILS' && el.classList.contains(ROW_CLASS) && !(el as HTMLElement).hidden
}

/** A row's action line ("Open in Files"), which follows it everywhere. */
function isActions(el: Element): boolean {
  return el.classList.contains(ACTIONS_CLASS)
}

/**
 * Nodes that may sit between two rows of one run: the empty text segment the
 * renderer opens after every call (sealed once the next call lands), and a
 * finished reasoning round. A live (open) reasoning block or any text ends
 * the run.
 */
function isQuiet(el: Element): boolean {
  if (el.classList.contains('msg-text-seg')) {
    return el.childElementCount === 0 && !el.textContent?.trim()
  }
  if (el.classList.contains('thinking-block')) return !(el as HTMLDetailsElement).open
  return false
}

/**
 * Everything a run may hold. Anything else inside one dissolves it. A
 * reasoning block stays a member when the reader opens it inside the group.
 */
function isMember(el: Element): boolean {
  return (
    el.tagName === 'SUMMARY' ||
    isToolRow(el) ||
    isActions(el) ||
    el.classList.contains('thinking-block') ||
    isQuiet(el)
  )
}

type Unit =
  | { kind: 'tool'; nodes: Element[] }
  | { kind: 'group'; group: HTMLDetailsElement }
  | { kind: 'quiet'; nodes: Element[] }
  | { kind: 'other' }

function unitsOf(body: Element): Unit[] {
  const units: Unit[] = []
  for (const child of Array.from(body.children)) {
    const prev = units[units.length - 1]
    if (child.classList.contains(TOOL_RUN_CLASS)) {
      units.push({ kind: 'group', group: child as HTMLDetailsElement })
    } else if (isToolRow(child)) {
      units.push({ kind: 'tool', nodes: [child] })
    } else if (isActions(child) && prev?.kind === 'tool') {
      prev.nodes.push(child)
    } else if (isQuiet(child)) {
      units.push({ kind: 'quiet', nodes: [child] })
    } else {
      units.push({ kind: 'other' })
    }
  }
  return units
}

/** Put a group's members back in the body, in place, and drop the group. */
function dissolve(group: HTMLElement): void {
  for (const node of Array.from(group.children)) {
    if (node.tagName !== 'SUMMARY') group.before(node)
  }
  group.remove()
}

function toolRowsOf(group: Element): Element[] {
  return Array.from(group.children).filter(isToolRow)
}

/** Header of a group: the first few distinct tool glyphs, a count, and what is running or failed. */
function refreshSummary(group: HTMLDetailsElement): void {
  const rows = toolRowsOf(group)
  const running = rows.filter((r) => r.classList.contains(`${ROW_CLASS}--running`))
  const failed = rows.filter((r) => r.classList.contains(`${ROW_CLASS}--error`)).length
  const icons: string[] = []
  for (const row of rows) {
    const icon = row.querySelector<HTMLElement>('.chat-tools-icon')?.dataset.icon ?? ''
    if (!icons.includes(icon)) icons.push(icon)
    if (icons.length === MAX_ICONS) break
  }
  const current = running.at(-1)?.querySelector('.chat-tools-name')?.textContent?.trim() ?? ''
  const signature = `${rows.length}|${icons.join(',')}|${running.length}|${current}|${failed}`
  group.classList.toggle(`${TOOL_RUN_CLASS}--running`, running.length > 0)
  group.classList.toggle(`${TOOL_RUN_CLASS}--error`, failed > 0)
  let summary = group.querySelector<HTMLElement>(':scope > summary')
  if (summary && summary.dataset.sig === signature) return
  if (!summary) {
    summary = document.createElement('summary')
    summary.className = `${TOOL_RUN_CLASS}__summary`
    group.prepend(summary)
  }
  summary.dataset.sig = signature
  summary.textContent = ''

  const glyphs = document.createElement('span')
  glyphs.className = `${TOOL_RUN_CLASS}__icons`
  glyphs.setAttribute('aria-hidden', 'true')
  for (const name of icons) {
    const glyph = document.createElement('span')
    glyph.className = 'chat-tools-icon'
    if (name) glyph.dataset.icon = name
    glyphs.appendChild(glyph)
  }
  summary.appendChild(glyphs)

  const title = document.createElement('span')
  title.className = `${TOOL_RUN_CLASS}__title`
  title.textContent = t('chat.toolRun.count').replace('{count}', String(rows.length))
  summary.appendChild(title)

  if (running.length) {
    const status = document.createElement('span')
    status.className = `${TOOL_RUN_CLASS}__status`
    status.dataset.status = 'running'
    status.textContent = current || t('chat.toolRun.running')
    summary.appendChild(status)
  } else if (failed) {
    const status = document.createElement('span')
    status.className = `${TOOL_RUN_CLASS}__status`
    status.dataset.status = 'error'
    status.textContent = t('chat.toolRun.failed').replace('{count}', String(failed))
    summary.appendChild(status)
  }
}

/**
 * Fold every run of ≥ TOOL_RUN_MIN consecutive tool rows in a message body
 * into one collapsed group. Idempotent: an existing group absorbs the rows
 * that arrive next to it, so a live turn grows one group instead of starting
 * a second. A group that came to hold anything else (a harness card swapped
 * in for a row, text in a segment) is dissolved and folded again around it.
 * `opened` holds the keys of groups the reader opened, so a group rebuilt
 * from history after the turn settles comes back open.
 */
export function foldToolRuns(body: HTMLElement, opened: Set<string> = new Set()): void {
  for (const group of Array.from(
    body.querySelectorAll<HTMLElement>(`:scope > .${TOOL_RUN_CLASS}`),
  )) {
    if (Array.from(group.children).some((node) => !isMember(node))) dissolve(group)
  }

  const units = unitsOf(body)
  // Runs: tool units and groups, with quiet units only between them.
  const runs: Unit[][] = []
  let run: Unit[] = []
  let pending: Unit[] = []
  const close = () => {
    if (run.length) runs.push(run)
    run = []
    pending = []
  }
  for (const unit of units) {
    if (unit.kind === 'tool' || unit.kind === 'group') {
      if (run.length) run.push(...pending)
      pending = []
      run.push(unit)
    } else if (unit.kind === 'quiet' && run.length) {
      pending.push(unit)
    } else {
      close()
    }
  }
  close()

  for (const members of runs) {
    const rows = members.reduce(
      (n, u) => n + (u.kind === 'tool' ? 1 : u.kind === 'group' ? toolRowsOf(u.group).length : 0),
      0,
    )
    const existing = members.find((u) => u.kind === 'group')
    if (!existing && rows < TOOL_RUN_MIN) continue
    let group: HTMLDetailsElement
    if (existing && existing.kind === 'group') {
      group = existing.group
    } else {
      const first = members[0] as Extract<Unit, { kind: 'tool' }>
      group = document.createElement('details')
      group.className = TOOL_RUN_CLASS
      const key = first.nodes[0]!.getAttribute('data-tool-id') ?? ''
      if (key) group.dataset.runKey = key
      group.open = Boolean(key && opened.has(key))
      group.addEventListener('toggle', () => {
        const runKey = group.dataset.runKey
        if (!runKey) return
        if (group.open) opened.add(runKey)
        else opened.delete(runKey)
      })
      first.nodes[0]!.before(group)
    }
    // Members in document order: those before the group go in front of its rows.
    const summary = group.querySelector(':scope > summary')
    let anchor: Element | null = summary ? summary.nextElementSibling : group.firstElementChild
    let seenGroup = false
    for (const unit of members) {
      if (unit.kind === 'group') {
        if (unit.group === group) {
          seenGroup = true
          anchor = null
          continue
        }
        for (const node of Array.from(unit.group.children)) {
          if (node.tagName !== 'SUMMARY') group.appendChild(node)
        }
        unit.group.remove()
        continue
      }
      if (unit.kind === 'other') continue
      for (const node of unit.nodes) {
        if (!seenGroup && anchor) group.insertBefore(node, anchor)
        else group.appendChild(node)
      }
    }
    refreshSummary(group)
  }

  // A member's state moved (running → done): keep every header current.
  for (const group of Array.from(
    body.querySelectorAll<HTMLDetailsElement>(`:scope > .${TOOL_RUN_CLASS}`),
  )) {
    refreshSummary(group)
  }
}

/** Every message body under `root` that holds a tool row. */
function bodiesOf(root: HTMLElement): Set<HTMLElement> {
  const bodies = new Set<HTMLElement>()
  for (const row of Array.from(root.querySelectorAll(`details.${ROW_CLASS}`))) {
    const body = row.closest<HTMLElement>('.msg-body')
    if (body && root.contains(body)) bodies.add(body)
  }
  return bodies
}

/**
 * Keep the tool runs of the transcript under `root` folded while it renders.
 * `bind` attaches to the element the transcript renders into (idempotent);
 * `unbind` stops (groups already drawn stay until the thread rebuilds).
 */
export function useToolRunFold(): {
  bind: (root: HTMLElement | null) => void
  unbind: () => void
} {
  const rootRef = useRef<HTMLElement | null>(null)
  const observerRef = useRef<MutationObserver | null>(null)
  const frameRef = useRef<number | null>(null)
  const opened = useRef(new Set<string>())

  const unbind = useCallback(() => {
    observerRef.current?.disconnect()
    observerRef.current = null
    if (frameRef.current !== null) cancelAnimationFrame(frameRef.current)
    frameRef.current = null
    rootRef.current = null
  }, [])

  const bind = useCallback(
    (root: HTMLElement | null) => {
      if (!root || rootRef.current === root) return
      unbind()
      rootRef.current = root
      const run = () => {
        frameRef.current = null
        for (const body of bodiesOf(root)) foldToolRuns(body, opened.current)
      }
      const observer = new MutationObserver(() => {
        if (frameRef.current !== null) return
        frameRef.current = requestAnimationFrame(run)
      })
      observer.observe(root, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ['class', 'open'],
      })
      observerRef.current = observer
      run()
    },
    [unbind],
  )

  useEffect(() => unbind, [unbind])

  return { bind, unbind }
}
