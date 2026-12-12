import { readFileSync } from 'node:fs'
import { renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { foldToolRuns, TOOL_RUN_CLASS, useToolRunFold } from './tool-run-fold'

/** A tool row as the shared renderer draws it. */
function row(id: string, name = 'exec_command', state = 'success', icon = 'terminal'): HTMLElement {
  const details = document.createElement('details')
  details.className = `chat-tools-collapse chat-tools-collapse--${state}`
  details.setAttribute('data-tool-id', id)
  details.setAttribute('data-tool-name', name)
  const summary = document.createElement('summary')
  summary.className = 'chat-tools-summary'
  const glyph = document.createElement('span')
  glyph.className = 'chat-tools-icon'
  glyph.dataset.icon = icon
  const label = document.createElement('span')
  label.className = 'chat-tools-name'
  label.textContent = name
  summary.append(glyph, label)
  details.appendChild(summary)
  return details
}

function seg(text = ''): HTMLElement {
  const el = document.createElement('div')
  el.className = 'msg-text-seg'
  if (text) el.innerHTML = `<p>${text}</p>`
  return el
}

function thinking(open: boolean): HTMLDetailsElement {
  const el = document.createElement('details')
  el.className = 'thinking-block'
  el.open = open
  return el
}

function actions(id: string): HTMLElement {
  const el = document.createElement('div')
  el.className = 'chat-tool-actions'
  el.dataset.toolActionsFor = id
  return el
}

function body(...children: HTMLElement[]): HTMLElement {
  const el = document.createElement('div')
  el.className = 'msg-body'
  el.append(...children)
  return el
}

function groups(el: HTMLElement): HTMLDetailsElement[] {
  return Array.from(el.querySelectorAll<HTMLDetailsElement>(`:scope > .${TOOL_RUN_CLASS}`))
}

function idsIn(group: Element): string[] {
  return Array.from(group.querySelectorAll(':scope > .chat-tools-collapse')).map(
    (r) => r.getAttribute('data-tool-id') ?? '',
  )
}

describe('foldToolRuns', () => {
  it('folds consecutive tool rows into one collapsed group and leaves the answer outside', () => {
    // The shape of the screenshot: a search, commands, a line of text, one more command.
    const b = body(
      seg('Looking in the vault.'),
      row('t1', 'grep_search', 'success', 'search'),
      seg(),
      row('t2'),
      actions('t2'),
      seg(),
      row('t3'),
      seg('Now the rules.'),
      row('t4'),
      seg('Both posts lack the report.'),
    )
    foldToolRuns(b)

    const [group, ...rest] = groups(b)
    expect(rest).toHaveLength(0)
    expect(group!.open).toBe(false)
    expect(idsIn(group!)).toEqual(['t1', 't2', 't3'])
    // The action line travels with its row.
    expect(group!.querySelector('[data-tool-actions-for="t2"]')?.previousElementSibling).toBe(
      group!.querySelector('[data-tool-id="t2"]'),
    )
    expect(group!.querySelector('.chat-tool-run__title')?.textContent).toBe('3 tool calls')
    const icons = Array.from(group!.querySelectorAll('.chat-tool-run__icons > .chat-tools-icon'))
    expect(icons.map((i) => (i as HTMLElement).dataset.icon)).toEqual(['search', 'terminal'])
    // Text stays where it was; the lone row after it is not folded.
    expect(b.firstElementChild?.textContent).toBe('Looking in the vault.')
    expect(group!.nextElementSibling?.textContent).toBe('Now the rules.')
    expect(b.querySelector(':scope > [data-tool-id="t4"]')).not.toBeNull()
  })

  it('leaves a single row alone', () => {
    const b = body(seg('hi'), row('t1'), seg('done'))
    foldToolRuns(b)
    expect(groups(b)).toHaveLength(0)
  })

  it('grows one group as a live turn adds rows, and names the call still running', () => {
    const b = body(row('t1'), seg(), row('t2'), seg())
    foldToolRuns(b)
    const group = groups(b)[0]!

    // The renderer appends the next call after the empty segment it opened.
    b.append(row('t3', 'web_fetch', 'running', 'globe'), seg())
    foldToolRuns(b)

    expect(groups(b)).toEqual([group])
    expect(idsIn(group)).toEqual(['t1', 't2', 't3'])
    expect(group.classList.contains(`${TOOL_RUN_CLASS}--running`)).toBe(true)
    const status = group.querySelector<HTMLElement>('.chat-tool-run__status')
    expect(status?.dataset.status).toBe('running')
    expect(status?.textContent).toBe('web_fetch')
    // The trailing segment, where the answer will stream, stays outside.
    expect(b.lastElementChild?.classList.contains('msg-text-seg')).toBe(true)

    // The call settles: the header drops the running state.
    const t3 = group.querySelector('[data-tool-id="t3"]')!
    t3.classList.replace('chat-tools-collapse--running', 'chat-tools-collapse--success')
    foldToolRuns(b)
    expect(group.classList.contains(`${TOOL_RUN_CLASS}--running`)).toBe(false)
    expect(group.querySelector('.chat-tool-run__status')).toBeNull()
  })

  it('counts failed calls in the header', () => {
    const b = body(
      row('t1'),
      row('t2', 'exec_command', 'error'),
      row('t3', 'exec_command', 'error'),
    )
    foldToolRuns(b)
    const group = groups(b)[0]!
    expect(group.classList.contains(`${TOOL_RUN_CLASS}--error`)).toBe(true)
    expect(group.querySelector('.chat-tool-run__status')?.textContent).toBe('2 failed')
  })

  it('takes finished reasoning into the run, but a live one ends it', () => {
    const closed = body(row('t1'), thinking(false), row('t2'))
    foldToolRuns(closed)
    expect(groups(closed)).toHaveLength(1)
    expect(groups(closed)[0]!.querySelector('.thinking-block')).not.toBeNull()

    const live = body(row('t1'), thinking(true), row('t2'))
    foldToolRuns(live)
    expect(groups(live)).toHaveLength(0)
  })

  it('keeps the group when the reader opens a reasoning block inside it', () => {
    const b = body(row('t1'), thinking(false), row('t2'))
    foldToolRuns(b)
    const group = groups(b)[0]!
    group.querySelector<HTMLDetailsElement>('.thinking-block')!.open = true
    foldToolRuns(b)
    expect(groups(b)).toEqual([group])
  })

  it('dissolves a group around a card swapped in for one of its rows', () => {
    const b = body(row('t1'), row('t2'), row('t3'), row('t4'), row('t5'))
    foldToolRuns(b)
    // A harness spawn: its row becomes a run card, which must stay in view.
    const card = document.createElement('div')
    card.className = 'acp-run'
    b.querySelector('[data-tool-id="t3"]')!.replaceWith(card)
    foldToolRuns(b)

    expect(card.parentElement).toBe(b)
    const [before, after] = groups(b)
    expect(idsIn(before!)).toEqual(['t1', 't2'])
    expect(idsIn(after!)).toEqual(['t4', 't5'])
    expect(before!.nextElementSibling).toBe(card)
  })

  it('reopens a group the reader opened once the thread is rebuilt', () => {
    const opened = new Set<string>()
    const first = body(row('t1'), row('t2'))
    document.body.appendChild(first)
    foldToolRuns(first, opened)
    const group = groups(first)[0]!
    group.open = true
    group.dispatchEvent(new Event('toggle'))
    expect(opened.has('t1')).toBe(true)
    first.remove()

    // History resync draws the same turn again from scratch.
    const rebuilt = body(row('t1'), row('t2'))
    foldToolRuns(rebuilt, opened)
    expect(groups(rebuilt)[0]!.open).toBe(true)
  })

  it('is idempotent', () => {
    const b = body(row('t1'), seg(), row('t2'), seg('answer'))
    foldToolRuns(b)
    const html = b.innerHTML
    foldToolRuns(b)
    expect(b.innerHTML).toBe(html)
  })
})

describe('useToolRunFold', () => {
  it('folds rows the transcript renders after binding, and stops when unbound', async () => {
    const root = document.createElement('div')
    const b = body()
    root.appendChild(b)
    document.body.appendChild(root)
    const { result } = renderHook(() => useToolRunFold())
    result.current.bind(root)

    b.append(row('t1'), seg(), row('t2'), seg())
    await waitFor(() => expect(groups(b)).toHaveLength(1))

    result.current.unbind()
    const other = body(row('u1'), row('u2'))
    root.appendChild(other)
    await new Promise((resolve) => requestAnimationFrame(() => resolve(null)))
    expect(groups(other)).toHaveLength(0)
    root.remove()
  })
})

describe('tool run skin', () => {
  it('styles the group like a tool row, with its own disclosure marker', () => {
    const css = readFileSync('src/renderer/src/views/chat/chat.css', 'utf8')
    expect(css).toMatch(/\.chat-tool-run \{/)
    expect(css).toMatch(/\.chat-tool-run__summary::-webkit-details-marker \{\s*display: none;/)
    expect(css).toMatch(/\.chat-tool-run\[open\] > \.chat-tool-run__summary::after \{/)
  })
})
