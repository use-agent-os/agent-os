import { CONNECTION_GRACE_MS } from '@/lib/gateway-methods'
import { resetFilesForTests } from '@/lib/workspace-files-view'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { STOPPED_GATEWAY } from '@shared/gateway'
import { useGateway } from '~/stores/gateway'
import { useUi } from '~/stores/ui'
import { AGE_TICK_MS, FilesView, type FilesViewProps } from './FilesView'

type Params = { path?: string; agentId?: string }
type Reply = (params: Params) => unknown

const replies = new Map<string, Reply>()
const rpc = {
  call: vi.fn(async (method: string, params: Params) => {
    const reply = replies.get(method)
    if (!reply) throw Object.assign(new Error('unknown method'), { code: 'METHOD_NOT_FOUND' })
    return reply(params)
  }),
  waitForConnection: vi.fn(async () => {}),
  // The connection's state, as the shared client reports it (`_state`).
  state: 'connected' as string,
  listeners: new Set<(state: string) => void>(),
  on(event: string, handler: (state: string) => void) {
    if (event !== '_state') return () => {}
    rpc.listeners.add(handler)
    return () => rpc.listeners.delete(handler)
  },
  setState(state: string) {
    rpc.state = state
    for (const handler of [...rpc.listeners]) handler(state)
  },
  methods: null as readonly string[] | null,
}
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))

const toast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }))
vi.mock('sonner', () => ({ toast }))

// pdf.js does not run under jsdom: the viewer is stood in for by its URL.
vi.mock('./PdfView', () => ({
  default: ({ url }: { url: string }) => <div data-testid="pdf" data-url={url} />,
}))

const NOW = Date.now()

const entry = (path: string, extra: Record<string, unknown>) => ({
  name: path.split('/').pop(),
  path,
  openable: true,
  mtimeMs: NOW - 3 * 86_400_000,
  ...extra,
})

type Tree = Record<string, unknown[]>
const MAIN: Tree = {
  '': [
    entry('docs', { type: 'directory' }),
    entry('src', { type: 'directory' }),
    entry('report', { type: 'directory' }),
    entry('notes.md', { type: 'file', kind: 'markdown', size: 18 }),
    entry('data.json', { type: 'file', kind: 'code', language: 'json', size: 8 }),
    entry('chart.png', { type: 'file', kind: 'image', size: 4 }),
    entry('paper.pdf', { type: 'file', kind: 'pdf', size: 4 }),
    entry('big.log', { type: 'file', kind: 'text', size: 3 * 1024 * 1024 }),
    entry('blob.bin', { type: 'file', kind: 'other', size: 300 }),
    entry('shortcut', { type: 'symlink', openable: false, reason: 'symlink' }),
  ],
  docs: [
    entry('docs/index.md', { type: 'file', kind: 'markdown', size: 40 }),
    entry('docs/setup.md', { type: 'file', kind: 'markdown', size: 10 }),
  ],
  src: [entry('src/lib', { type: 'directory' }), entry('src/main.py', { type: 'file' })],
  'src/lib': [entry('src/lib/util.py', { type: 'file', kind: 'code', language: 'python' })],
  report: [entry('report/q3.md', { type: 'file', kind: 'markdown', size: 9 })],
}
const RESEARCH: Tree = { '': [entry('paper.md', { type: 'file', kind: 'markdown' })] }
const SPARE: Tree = {
  '': [
    entry('empty.md', { type: 'file', kind: 'markdown', size: 0 }),
    entry('empty.txt', { type: 'file', kind: 'text', size: 0 }),
  ],
}
const TREES: Record<string, Tree> = { main: MAIN, research: RESEARCH, spare: SPARE }

const TEXT: Record<string, Record<string, unknown>> = {
  'notes.md': { kind: 'markdown', content: '# Notes\n\nhello **there**', previewable: true },
  'data.json': {
    kind: 'code',
    language: 'json',
    content: '{"a": 1}\n{"b": 2}\n',
    previewable: true,
  },
  'docs/index.md': {
    kind: 'markdown',
    content: 'See [setup](./setup.md) and [the web](https://example.com).',
    previewable: true,
  },
  'docs/setup.md': { kind: 'markdown', content: '# Setup steps', previewable: true },
  'report/q3.md': { kind: 'markdown', content: '# Q3', previewable: true },
  'big.log': {
    kind: 'text',
    content: 'line\n',
    previewable: true,
    truncated: true,
    size: 3 * 1024 * 1024,
  },
  'blob.bin': { kind: 'other', content: '', previewable: false, reason: 'binary' },
  'empty.md': { kind: 'markdown', content: '', previewable: true, size: 0 },
  'empty.txt': { kind: 'text', content: '', previewable: true, size: 0 },
}

function refusal(code: string) {
  return Object.assign(new Error(code), { code: 'INVALID_REQUEST', details: { code } })
}

let paneWidth = 400
let client: QueryClient

function wrap(node: ReactNode) {
  return <QueryClientProvider client={client}>{node}</QueryClientProvider>
}

const BASE: FilesViewProps = {
  sessionKey: 'agent:main:s1',
  agentId: 'main',
  active: true,
  reveal: null,
}

function mount(props: Partial<FilesViewProps> = {}) {
  const view = render(wrap(<FilesView {...BASE} {...props} />))
  return {
    ...view,
    update: (next: Partial<FilesViewProps>) =>
      view.rerender(wrap(<FilesView {...BASE} {...props} {...next} />)),
  }
}

const row = (name: string) => screen.findByRole('treeitem', { name })
/** A folder's line as drawn in the tree (its words are also said in a live region). */
const HINT = { selector: '.files-tree__hint, .files-tree__hint > span' }
const calls = (method: string) => rpc.call.mock.calls.filter(([m]) => m === method)

beforeEach(() => {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  resetFilesForTests()
  rpc.call.mockClear()
  rpc.methods = null
  rpc.state = 'connected'
  replies.clear()
  replies.set('workspace.files.list', ({ path = '', agentId = '' }) => {
    const tree = TREES[agentId] ?? {}
    if (!(path in tree)) throw refusal('workspace.not_found')
    return { path, entries: tree[path], truncated: false, total: tree[path]!.length }
  })
  replies.set('workspace.files.read', ({ path = '' }) => {
    if (!(path in TEXT)) throw refusal('workspace.denied')
    return { path, size: 10, mtimeMs: NOW, truncated: false, ...TEXT[path] }
  })
  replies.set('workspace.files.download', ({ path = '' }) => ({
    url: `/api/v1/artifacts/download/conn-1/t${path.replace(/\W/g, '')}`,
    kind: path.endsWith('.pdf') ? 'pdf' : 'image',
    name: path.split('/').pop(),
    mime: 'application/octet-stream',
    size: 4,
  }))
  useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'running' } })
  paneWidth = 400
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
    this: HTMLElement,
  ) {
    const width = this.classList.contains('files') ? paneWidth : 0
    return { width, height: 0, top: 0, left: 0, right: width, bottom: 0, x: 0, y: 0 } as DOMRect
  })
  Element.prototype.scrollIntoView = vi.fn()
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
  toast.success.mockReset()
  toast.error.mockReset()
})

describe('gating', () => {
  it('says the engine is too old, and asks for nothing, when the gateway lacks Files', async () => {
    rpc.methods = ['chat.send', 'browser.status']
    const user = userEvent.setup()
    const original = useUi.getState().openSettings
    const openSettings = vi.fn()
    useUi.setState({ openSettings })
    mount()
    expect(screen.getByText('Update the engine to browse files')).toBeInTheDocument()
    expect(rpc.call).not.toHaveBeenCalled()
    await user.click(screen.getByRole('button', { name: 'Open Settings' }))
    expect(openSettings).toHaveBeenCalledWith('about')
    useUi.setState({ openSettings: original })
  })

  it('tries a gateway that lists no methods, and says it is too old on METHOD_NOT_FOUND', async () => {
    replies.clear()
    mount()
    expect(await screen.findByText('Update the engine to browse files')).toBeInTheDocument()
    expect(calls('workspace.files.list')).toHaveLength(1)
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
  })

  it('opens when the gateway lists the Files methods', async () => {
    rpc.methods = ['workspace.files.list', 'workspace.files.read']
    mount()
    expect(await row('notes.md')).toBeInTheDocument()
  })

  it('shows the offline state and calls nothing while the gateway is off', () => {
    useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'stopped' } })
    mount()
    expect(screen.getByText('Gateway off')).toBeInTheDocument()
    expect(
      screen.getByText('The gateway is not running. Start it from the sidebar.'),
    ).toBeInTheDocument()
    expect(rpc.call).not.toHaveBeenCalled()
  })

  it('says it is waiting while the gateway starts', () => {
    useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'starting' } })
    mount()
    expect(screen.getByText('Waiting for the gateway')).toBeInTheDocument()
  })
})

describe('connection', () => {
  it('shows the offline state when the connection drops, past a short grace, and comes back', async () => {
    mount()
    await row('notes.md')
    vi.useFakeTimers()
    act(() => rpc.setState('disconnected'))
    act(() => {
      vi.advanceTimersByTime(CONNECTION_GRACE_MS - 500)
    })
    // A short drop does not flash the offline state.
    expect(screen.getByRole('tree')).toBeInTheDocument()
    act(() => {
      vi.advanceTimersByTime(500)
    })
    // A gateway the app did not start: its supervisor still says running.
    expect(useGateway.getState().status.state).toBe('running')
    expect(screen.getByText('Not connected to the gateway')).toBeInTheDocument()
    expect(screen.queryByRole('tree')).toBeNull()
    vi.useRealTimers()
    act(() => rpc.setState('connected'))
    expect(await row('notes.md')).toBeInTheDocument()
  })
})

describe('whole-tab states', () => {
  it('tells a missing workspace from an empty one, and offers no retry for it', async () => {
    replies.set('workspace.files.list', () => ({ path: '', entries: [], exists: false }))
    const view = mount()
    expect(await screen.findByText('No workspace yet')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
    view.unmount()
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    replies.set('workspace.files.list', () => ({ path: '', entries: [], exists: true }))
    mount()
    expect(await screen.findByText('Nothing here yet')).toBeInTheDocument()
  })

  it('shows a failed first listing with the gateway message and a retry', async () => {
    replies.set('workspace.files.list', () => {
      throw new Error('socket closed')
    })
    const user = userEvent.setup()
    mount()
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load')
    expect(screen.getByText('socket closed')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(calls('workspace.files.list')).toHaveLength(2))
  })
})

describe('agent scoping', () => {
  it('sends the agent id with every request and never shows another agent’s cache', async () => {
    const user = userEvent.setup()
    const view = mount()
    await user.click(await row('notes.md'))
    expect(await screen.findByRole('heading', { name: 'Notes' })).toBeInTheDocument()
    for (const [, params] of rpc.call.mock.calls) expect(params).toMatchObject({ agentId: 'main' })

    view.update({ sessionKey: 'agent:research:s2', agentId: 'research' })
    expect(await row('paper.md')).toBeInTheDocument()
    expect(screen.queryByRole('treeitem', { name: 'notes.md' })).toBeNull()
    expect(screen.queryByRole('heading', { name: 'Notes' })).toBeNull()
    expect(calls('workspace.files.list').at(-1)?.[1]).toEqual({ path: '', agentId: 'research' })
  })
})

describe('tree', () => {
  it('lists the root and reads a folder only when it is opened', async () => {
    const user = userEvent.setup()
    mount()
    expect(await row('docs')).toHaveAttribute('aria-expanded', 'false')
    expect(calls('workspace.files.list')).toEqual([
      ['workspace.files.list', { path: '', agentId: 'main' }],
    ])
    await user.click(await row('docs'))
    expect(await row('setup.md')).toHaveAttribute('aria-level', '2')
    expect(calls('workspace.files.list')).toHaveLength(2)
  })

  it('closes the folders opened beneath one that is collapsed', async () => {
    const user = userEvent.setup()
    mount()
    await user.click(await row('src'))
    await user.click(await row('lib'))
    expect(await row('util.py')).toBeInTheDocument()
    await user.click(await row('src'))
    await user.click(await row('src'))
    expect(await row('lib')).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByRole('treeitem', { name: 'util.py' })).toBeNull()
  })

  it('walks with the keyboard and is one tab stop', async () => {
    const user = userEvent.setup()
    mount()
    const docs = await row('docs')
    const tree = screen.getByRole('tree')
    await waitFor(() =>
      expect(
        within(tree)
          .getAllByRole('treeitem')
          .filter((r) => r.tabIndex === 0),
      ).toEqual([docs]),
    )
    docs.focus()
    await user.keyboard('{ArrowRight}')
    expect(await row('index.md')).toBeInTheDocument()
    await user.keyboard('{ArrowRight}')
    expect(await row('index.md')).toHaveFocus()
    await user.keyboard('{ArrowLeft}')
    expect(docs).toHaveFocus()
    await user.keyboard('{ArrowLeft}')
    expect(screen.queryByRole('treeitem', { name: 'index.md' })).toBeNull()
    await user.keyboard('{End}')
    expect(await row('shortcut')).toHaveFocus()
    await user.keyboard('{Home}')
    expect(docs).toHaveFocus()
    await user.keyboard('{ArrowDown}{ArrowDown}{ArrowDown}{Enter}')
    expect(await screen.findByRole('heading', { name: 'Notes' })).toBeInTheDocument()
  })

  it('keeps one tab stop after the arrows move focus away from the selected row', async () => {
    // Two panes: the tree stays beside the open file.
    paneWidth = 760
    const user = userEvent.setup()
    mount()
    await user.click(await row('notes.md'))
    expect(await screen.findByRole('heading', { name: 'Notes' })).toBeInTheDocument()
    const tree = screen.getByRole('tree')
    const stops = () =>
      within(tree)
        .getAllByRole('treeitem')
        .filter((r) => r.tabIndex === 0)
    const notes = await row('notes.md')
    await waitFor(() => expect(stops()).toEqual([notes]))
    // Another row takes focus, and the arrows walk on from it.
    act(() => screen.getByRole('treeitem', { name: 'docs' }).focus())
    expect(stops()).toEqual([screen.getByRole('treeitem', { name: 'docs' })])
    await user.keyboard('{ArrowDown}')
    const src = screen.getByRole('treeitem', { name: 'src' })
    expect(src).toHaveFocus()
    expect(stops()).toEqual([src])
    // Tab leaves the tree instead of stopping at the selected row.
    await user.tab()
    expect(tree.contains(document.activeElement)).toBe(false)
    // Away from the tree, its stop is the selected row again.
    expect(stops()).toEqual([notes])
  })

  it('shows a blocked entry as disabled with the reason, and opens nothing for it', async () => {
    const user = userEvent.setup()
    mount()
    const link = await row('shortcut')
    expect(link).toHaveAttribute('aria-disabled', 'true')
    expect(link.title).toMatch(/not followed/)
    expect(link).toHaveAttribute('aria-description', link.title)
    expect(link.querySelector('.files-row__why')).toHaveTextContent('link')
    await user.click(link)
    expect(calls('workspace.files.read')).toHaveLength(0)
    expect(calls('workspace.files.download')).toHaveLength(0)
  })

  it('says how much of a long folder is listed', async () => {
    replies.set('workspace.files.list', () => ({
      path: '',
      entries: MAIN['']!.slice(0, 2),
      truncated: true,
      total: 800,
    }))
    mount()
    expect(await screen.findByText('Showing the first 2 of 800 items')).toBeInTheDocument()
  })

  it('says a refused folder is hidden and keeps the rest of the tree usable', async () => {
    const list = replies.get('workspace.files.list')!
    replies.set('workspace.files.list', (params) => {
      if (params.path === 'src') throw refusal('workspace.denied')
      return list(params)
    })
    const user = userEvent.setup()
    mount()
    await user.click(await row('src'))
    expect(await screen.findByText('This folder is not shown here', HINT)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
    await user.click(await row('docs'))
    expect(await row('setup.md')).toBeInTheDocument()
    // Under a filter the refused folder can hold no match: it goes.
    await user.type(screen.getByRole('searchbox'), 'setup')
    expect(await row('setup.md')).toBeInTheDocument()
    expect(screen.queryByRole('treeitem', { name: 'src' })).toBeNull()
    expect(screen.queryByText('This folder is not shown here', HINT)).toBeNull()
  })

  it('offers a retry for a folder that failed to load', async () => {
    const list = replies.get('workspace.files.list')!
    let fail = true
    replies.set('workspace.files.list', (params) => {
      if (params.path === 'src' && fail) throw new Error('boom')
      return list(params)
    })
    const user = userEvent.setup()
    mount()
    await user.click(await row('src'))
    expect(await screen.findByText('Could not load this folder', HINT)).toBeInTheDocument()
    fail = false
    await user.click(screen.getByText('Try again'))
    expect(await row('lib')).toBeInTheDocument()
  })

  it('owns only rows in the tree: a folder line describes its folder and is said outside', async () => {
    const list = replies.get('workspace.files.list')!
    replies.set('workspace.files.list', (params) => {
      if (params.path === 'src') throw new Error('boom')
      return list(params)
    })
    const user = userEvent.setup()
    mount()
    await user.click(await row('src'))
    const line = await screen.findByText('Could not load this folder', HINT)
    const tree = screen.getByRole('tree')
    // Nothing but treeitems is exposed inside the tree.
    expect(within(tree).queryByRole('alert')).toBeNull()
    expect(within(tree).queryByRole('status')).toBeNull()
    expect(within(tree).queryByRole('button', { name: 'Try again' })).toBeNull()
    expect(line.closest('[aria-hidden="true"]')).not.toBeNull()
    // The folder carries it, and an alert outside the tree says it once.
    expect(screen.getByRole('treeitem', { name: 'src' })).toHaveAccessibleDescription(
      'Could not load this folder',
    )
    const alert = screen.getByRole('alert')
    expect(tree.contains(alert)).toBe(false)
    expect(alert).toHaveTextContent('Could not load this folder')
  })

  it('says top-level lines (truncated, nothing matches) outside the tree', async () => {
    replies.set('workspace.files.list', () => ({
      path: '',
      entries: MAIN['']!.slice(0, 2),
      truncated: true,
      total: 800,
    }))
    const user = userEvent.setup()
    mount()
    const truncated = await screen.findByText('Showing the first 2 of 800 items')
    expect(screen.getByRole('tree').contains(truncated)).toBe(false)
    expect(truncated).toHaveAttribute('role', 'status')
    await user.type(screen.getByRole('searchbox'), 'zzz')
    const none = screen.getByText('No file in the open folders matches')
    expect(none).toHaveAttribute('role', 'status')
    expect(screen.queryByRole('tree')?.contains(none) ?? false).toBe(false)
  })

  it('titles a row only when the title adds something: a blocked reason, a cut name', async () => {
    mount()
    const notes = await row('notes.md')
    expect(notes).not.toHaveAttribute('title')
    expect(screen.getByRole('treeitem', { name: 'shortcut' })).toHaveAttribute('title')
    const name = notes.querySelector('.files-row__name') as HTMLElement
    Object.defineProperty(name, 'scrollWidth', { configurable: true, value: 300 })
    Object.defineProperty(name, 'clientWidth', { configurable: true, value: 120 })
    fireEvent.pointerEnter(notes)
    expect(notes).toHaveAttribute('title', 'notes.md')
  })
})

describe('filter', () => {
  it('filters by name, says when nothing matches, and Escape clears it', async () => {
    const user = userEvent.setup()
    mount()
    await row('notes.md')
    const input = screen.getByRole('searchbox', { name: 'Filter by name' })
    await user.type(input, 'json')
    expect(screen.queryByRole('treeitem', { name: 'notes.md' })).toBeNull()
    expect(screen.getByRole('treeitem', { name: 'data.json' })).toBeInTheDocument()
    await user.type(input, 'zzz')
    expect(screen.getByText('No file in the open folders matches')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Clear filter' }))
    expect(input).toHaveValue('')
    await user.type(input, 'x{Escape}')
    expect(input).toHaveValue('')
    expect(screen.getByRole('treeitem', { name: 'notes.md' })).toBeInTheDocument()
  })
})

describe('one pane or two', () => {
  it('shows one pane at a time under 640 px, with Back', async () => {
    const user = userEvent.setup()
    mount()
    await user.click(await row('notes.md'))
    expect(await screen.findByRole('heading', { name: 'Notes' })).toBeInTheDocument()
    expect(screen.queryByRole('tree')).toBeNull()
    expect(document.querySelector('.files')).toHaveAttribute('data-mode', 'file')
    await waitFor(() => expect(document.querySelector('.files-preview__body')).toHaveFocus())
    await user.click(screen.getByRole('button', { name: 'Back to files' }))
    expect(await row('notes.md')).toHaveAttribute('aria-selected', 'true')
    await waitFor(() => expect(screen.getByRole('treeitem', { name: 'notes.md' })).toHaveFocus())
    expect(screen.queryByRole('heading', { name: 'Notes' })).toBeNull()
  })

  it('names the preview body, the focus target of a reveal, as a region', async () => {
    const view = mount()
    await row('notes.md')
    view.update({ reveal: { path: 'notes.md', nonce: 1 } })
    const region = await screen.findByRole('region', { name: 'notes.md' })
    expect(region).toHaveClass('files-preview__body')
    await waitFor(() => expect(region).toHaveFocus())
  })

  it('shows the tree beside the file from 640 px, with no Back', async () => {
    paneWidth = 760
    const user = userEvent.setup()
    mount()
    expect(await screen.findByText('Pick a file to preview')).toBeInTheDocument()
    await user.click(await row('notes.md'))
    expect(await screen.findByRole('heading', { name: 'Notes' })).toBeInTheDocument()
    expect(screen.getByRole('tree')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Back to files' })).toBeNull()
  })

  describe('when the tab narrows from two panes to one', () => {
    const resized = new Set<ResizeObserverCallback>()
    beforeEach(() => {
      vi.stubGlobal(
        'ResizeObserver',
        class {
          constructor(private cb: ResizeObserverCallback) {}
          observe() {
            resized.add(this.cb)
          }
          disconnect() {
            resized.delete(this.cb)
          }
          unobserve() {}
        },
      )
    })
    afterEach(() => {
      resized.clear()
      vi.unstubAllGlobals()
    })
    const narrow = () => {
      paneWidth = 400
      act(() => {
        for (const cb of resized) cb([], {} as ResizeObserver)
      })
    }

    it('moves focus from the tree, which goes away, to the file shown', async () => {
      paneWidth = 760
      const user = userEvent.setup()
      mount()
      await user.click(await row('notes.md'))
      expect(await screen.findByRole('heading', { name: 'Notes' })).toBeInTheDocument()
      const notes = screen.getByRole('treeitem', { name: 'notes.md' })
      act(() => notes.focus())
      narrow()
      expect(screen.queryByRole('tree')).toBeNull()
      expect(document.querySelector('.files-preview__body')).toHaveFocus()
    })

    it('leaves focus that moved elsewhere after a control in the tab went away', async () => {
      paneWidth = 760
      const user = userEvent.setup()
      const outside = document.createElement('button')
      outside.textContent = 'Elsewhere'
      document.body.append(outside)
      mount()
      await user.click(await row('notes.md'))
      await screen.findByRole('heading', { name: 'Notes' })
      await user.type(screen.getByRole('searchbox'), 'no')
      // Clear goes away under the focus it took, then another control takes focus.
      await user.click(screen.getByRole('button', { name: 'Clear filter' }))
      expect(screen.queryByRole('button', { name: 'Clear filter' })).toBeNull()
      act(() => outside.focus())
      narrow()
      expect(screen.queryByRole('tree')).toBeNull()
      expect(outside).toHaveFocus()
      outside.remove()
    })

    it('leaves focus outside the tab where it is when the tab flips', async () => {
      paneWidth = 760
      const user = userEvent.setup()
      const outside = document.createElement('button')
      document.body.append(outside)
      mount()
      await user.click(await row('notes.md'))
      await screen.findByRole('heading', { name: 'Notes' })
      act(() => screen.getByRole('treeitem', { name: 'notes.md' }).focus())
      act(() => outside.focus())
      narrow()
      expect(outside).toHaveFocus()
      outside.remove()
    })

    it('moves focus from the preview, which goes away, to the tree', async () => {
      paneWidth = 760
      const user = userEvent.setup()
      mount()
      await user.click(await row('docs'))
      await user.click(await row('index.md'))
      await screen.findByText('setup')
      // A breadcrumb shows its folder in the tree; the file stays beside it.
      const crumb = within(screen.getByRole('navigation', { name: 'File path' })).getByRole(
        'button',
        { name: 'docs' },
      )
      await user.click(crumb)
      await waitFor(() => expect(screen.getByRole('treeitem', { name: 'docs' })).toHaveFocus())
      const copy = screen.getByRole('button', { name: 'Copy path' })
      act(() => copy.focus())
      narrow()
      expect(screen.queryByRole('heading', { name: 'Notes' })).toBeNull()
      expect(document.activeElement).not.toBe(document.body)
      expect(screen.getByRole('tree').contains(document.activeElement)).toBe(true)
    })
  })
})

describe('breadcrumbs', () => {
  it('collapses the folders that do not fit into one "…" crumb that shows the nearest', async () => {
    vi.mocked(HTMLElement.prototype.getBoundingClientRect).mockImplementation(function (
      this: HTMLElement,
    ) {
      const kind = this.dataset.crumb
      const width = this.classList.contains('files')
        ? paneWidth
        : this.classList.contains('files-crumbs')
          ? 150
          : kind === 'folder'
            ? 80
            : kind === 'file'
              ? 140
              : kind === 'more'
                ? 24
                : 0
      return { width, height: 0, top: 0, left: 0, right: width, bottom: 0, x: 0, y: 0 } as DOMRect
    })
    const user = userEvent.setup()
    const view = mount()
    await row('notes.md')
    view.update({ reveal: { path: 'src/lib/util.py', nonce: 1 } })
    const trail = await screen.findByRole('navigation', { name: 'File path' })
    const more = await within(trail).findByRole('button', { name: 'src/lib' })
    expect(more).toHaveTextContent('…')
    expect(within(trail).queryByRole('button', { name: 'src' })).toBeNull()
    expect(within(trail).queryByRole('button', { name: 'lib' })).toBeNull()
    // The file stays the last crumb, at least as wide as its minimum. The
    // floor is on the item: the item's min-width is what lets it shrink.
    const file = within(trail).getByText('util.py', { selector: '[aria-current="page"]' })
    expect(file.closest('li')?.style.getPropertyValue('--crumb-min')).toBe('96px')
    expect(file.closest('li')).toBe(trail.querySelector('ol > li:last-child'))
    await user.click(more)
    await waitFor(() => expect(screen.getByRole('treeitem', { name: 'lib' })).toHaveFocus())
  })

  it('shows every folder when they fit, each never narrower than a few letters', async () => {
    vi.mocked(HTMLElement.prototype.getBoundingClientRect).mockImplementation(function (
      this: HTMLElement,
    ) {
      const kind = this.dataset.crumb
      const width = this.classList.contains('files')
        ? paneWidth
        : this.classList.contains('files-crumbs')
          ? 600
          : kind === 'folder'
            ? 80
            : kind
              ? 30
              : 0
      return { width, height: 0, top: 0, left: 0, right: width, bottom: 0, x: 0, y: 0 } as DOMRect
    })
    const view = mount()
    await row('notes.md')
    view.update({ reveal: { path: 'src/lib/util.py', nonce: 1 } })
    const trail = await screen.findByRole('navigation', { name: 'File path' })
    const src = await within(trail).findByRole('button', { name: 'src' })
    expect(within(trail).getByRole('button', { name: 'lib' })).toBeInTheDocument()
    expect(within(trail).queryByText('…', { selector: 'button' })).toBeNull()
    expect(src.closest('li')?.style.getPropertyValue('--crumb-min')).toBe('56px')
  })
})

describe('reveal', () => {
  it('shows a file with its folders open and the filter cleared', async () => {
    const user = userEvent.setup()
    const view = mount()
    await row('notes.md')
    await user.type(screen.getByRole('searchbox'), 'zzz')
    view.update({ reveal: { path: 'report/q3.md', nonce: 1 } })
    expect(await screen.findByRole('heading', { name: 'Q3' })).toBeInTheDocument()
    await waitFor(() => expect(document.querySelector('.files-preview__body')).toHaveFocus())
    await user.click(screen.getByRole('button', { name: 'Back to files' }))
    expect(await row('report')).toHaveAttribute('aria-expanded', 'true')
    expect(await row('q3.md')).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByRole('searchbox')).toHaveValue('')
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled()
  })

  it('opens a folder, scrolls its row into view and focuses it', async () => {
    paneWidth = 760
    const view = mount()
    await row('notes.md')
    view.update({ reveal: { path: 'src/lib', nonce: 1 } })
    const lib = await row('lib')
    await waitFor(() => expect(lib).toHaveAttribute('aria-expanded', 'true'))
    expect(await row('util.py')).toBeInTheDocument()
    await waitFor(() => expect(lib).toHaveFocus())
    expect(lib).toHaveAttribute('data-current', 'true')
    expect(Element.prototype.scrollIntoView).toHaveBeenCalled()
  })

  it('handles each request once, even when the tab is mounted again', async () => {
    const reveal = { path: 'report/q3.md', nonce: 7 }
    const user = userEvent.setup()
    const view = mount({ reveal })
    expect(await screen.findByRole('heading', { name: 'Q3' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Back to files' }))
    view.unmount()
    mount({ reveal })
    expect(await row('q3.md')).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Q3' })).toBeNull()
  })

  it('does not read the file selected before while a reveal is on its way', async () => {
    const user = userEvent.setup()
    const first = mount()
    await user.click(await row('notes.md'))
    await screen.findByRole('heading', { name: 'Notes' })
    first.unmount()
    // The panel opens again later on a reveal: nothing is cached any more.
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    rpc.call.mockClear()
    mount({ reveal: { path: 'report/q3.md', nonce: 1 } })
    await screen.findByRole('heading', { name: 'Q3' })
    const reads = calls('workspace.files.read').map(([, params]) => params.path)
    expect(reads).toEqual(['report/q3.md'])
  })

  it('leaves the file on screen alone while a folder is revealed beside it', async () => {
    paneWidth = 760
    const user = userEvent.setup()
    const view = mount()
    await user.click(await row('paper.pdf'))
    const pdf = await screen.findByTestId('pdf')
    const tickets = calls('workspace.files.download').length
    // A folder whose parent is listed: known to be a folder before it is shown.
    view.update({ reveal: { path: 'src', nonce: 1 } })
    expect(screen.getByTestId('pdf')).toBe(pdf)
    await waitFor(() => expect(screen.getByRole('treeitem', { name: 'src' })).toHaveFocus())
    expect(screen.getByTestId('pdf')).toBe(pdf)
    expect(calls('workspace.files.download')).toHaveLength(tickets)
  })

  it('leaves the file on screen alone while the folder of a reveal is still being listed', async () => {
    paneWidth = 760
    const user = userEvent.setup()
    const view = mount()
    await user.click(await row('paper.pdf'))
    const pdf = await screen.findByTestId('pdf')
    const tickets = calls('workspace.files.download').length
    const list = replies.get('workspace.files.list')!
    let answer!: () => void
    replies.set('workspace.files.list', (params) =>
      params.path === 'src'
        ? new Promise((resolve) => {
            answer = () => resolve(list(params))
          })
        : list(params),
    )
    // Until `src` answers, `src/lib` may be a file or a folder.
    view.update({ reveal: { path: 'src/lib', nonce: 1 } })
    await waitFor(() => expect(answer).toBeDefined())
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 200))
    })
    expect(screen.getByTestId('pdf')).toBe(pdf)
    expect(screen.queryByText('Loading')).toBeNull()
    await act(async () => answer())
    await waitFor(() => expect(screen.getByRole('treeitem', { name: 'lib' })).toHaveFocus())
    expect(screen.getByTestId('pdf')).toBe(pdf)
    expect(calls('workspace.files.download')).toHaveLength(tickets)
  })

  it('does not replay a handled reveal after a round trip through another session', async () => {
    const user = userEvent.setup()
    const view = mount()
    await row('notes.md')
    // The store hands a reveal once; the panel clears it when the session changes.
    view.update({ reveal: { path: 'report/q3.md', nonce: 1 } })
    expect(await screen.findByRole('heading', { name: 'Q3' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Back to files' }))
    await user.click(await row('notes.md'))
    await screen.findByRole('heading', { name: 'Notes' })

    view.update({ sessionKey: 'agent:main:s2', reveal: null })
    await row('notes.md')
    view.update({ sessionKey: 'agent:main:s1', reveal: null })
    await screen.findByRole('heading', { name: 'Notes' })
    // Give a replay every chance to land: the parent listing is cached.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(screen.queryByRole('heading', { name: 'Q3' })).toBeNull()
    expect(screen.getByRole('heading', { name: 'Notes' })).toBeInTheDocument()
  })

  it('does not replay a handled reveal when the tab comes back after the gateway was away', async () => {
    const user = userEvent.setup()
    const view = mount()
    await row('notes.md')
    view.update({ reveal: { path: 'report/q3.md', nonce: 1 } })
    expect(await screen.findByRole('heading', { name: 'Q3' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Back to files' }))
    await user.click(await row('notes.md'))
    await screen.findByRole('heading', { name: 'Notes' })

    act(() => useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'stopped' } }))
    act(() => useGateway.setState({ status: { ...STOPPED_GATEWAY, state: 'running' } }))
    await screen.findByRole('heading', { name: 'Notes' })
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20))
    })
    expect(screen.queryByRole('heading', { name: 'Q3' })).toBeNull()
  })
})

describe('previews', () => {
  it('renders Markdown, and shows its source with a line gutter on request', async () => {
    paneWidth = 760
    const user = userEvent.setup()
    mount()
    await user.click(await row('notes.md'))
    expect(await screen.findByRole('heading', { name: 'Notes' })).toBeInTheDocument()
    await user.click(screen.getByRole('radio', { name: 'Source' }))
    expect(screen.queryByRole('heading', { name: 'Notes' })).toBeNull()
    expect(document.querySelector('.files-code__src')?.textContent).toContain('# Notes')
    expect(document.querySelector('.files-code__gutter')?.textContent).toBe('1\n2\n3')
  })

  it('highlights code through the shared highlighter', async () => {
    const user = userEvent.setup()
    mount()
    await user.click(await row('data.json'))
    await waitFor(() => expect(document.querySelector('.files-code .hljs-attr')).not.toBeNull())
    expect(document.querySelector('.files-code__gutter')?.textContent).toBe('1\n2')
    expect(screen.queryByRole('radiogroup')).toBeNull()
  })

  it('opens a relative Markdown link as a workspace file', async () => {
    const user = userEvent.setup()
    mount({ reveal: { path: 'docs/index.md', nonce: 1 } })
    const link = await screen.findByRole('link', { name: 'setup' })
    expect(screen.getByRole('link', { name: 'the web' })).toHaveAttribute('target', '_blank')
    await user.click(link)
    expect(await screen.findByRole('heading', { name: 'Setup steps' })).toBeInTheDocument()
    expect(screen.getByText('setup.md', { selector: '[aria-current="page"]' })).toBeInTheDocument()
  })

  it('shows an image from its ticket without reading it as text', async () => {
    const user = userEvent.setup()
    mount()
    await user.click(await row('chart.png'))
    const image = await screen.findByRole('img', { name: 'chart.png' })
    expect(image).toHaveAttribute('src', '/api/v1/artifacts/download/conn-1/tchartpng')
    expect(calls('workspace.files.read')).toHaveLength(0)
    expect(calls('workspace.files.download')[0]?.[1]).toEqual({
      path: 'chart.png',
      agentId: 'main',
    })
  })

  it('draws a PDF from its ticket', async () => {
    const user = userEvent.setup()
    mount()
    await user.click(await row('paper.pdf'))
    expect(await screen.findByTestId('pdf')).toHaveAttribute(
      'data-url',
      '/api/v1/artifacts/download/conn-1/tpaperpdf',
    )
  })

  it('shows cut text with a note saying how much is shown', async () => {
    const user = userEvent.setup()
    mount()
    await user.click(await row('big.log'))
    expect(await screen.findByRole('note')).toHaveTextContent('Showing the first 1.0 MB of 3.0 MB.')
  })

  it('says when a file changed in short: Today and the time, the full date as its title', async () => {
    const user = userEvent.setup()
    mount()
    await user.click(await row('notes.md'))
    await screen.findByRole('heading', { name: 'Notes' })
    const meta = document.querySelector('.files-head__meta') as HTMLElement
    const at = new Date(NOW)
    const time = `${String(at.getHours()).padStart(2, '0')}:${String(at.getMinutes()).padStart(2, '0')}`
    expect(meta).toHaveTextContent(`10 B · Today ${time}`)
    expect(meta.title).toMatch(/^Changed /)
  })

  it('says a file is empty instead of showing a blank preview', async () => {
    const user = userEvent.setup()
    mount({ agentId: 'spare' })
    await user.click(await row('empty.md'))
    expect(await screen.findByText('This file is empty')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Back to files' }))
    await user.click(await row('empty.txt'))
    expect(await screen.findByText('This file is empty')).toBeInTheDocument()
  })

  it('says when a file has no preview', async () => {
    const user = userEvent.setup()
    mount()
    await user.click(await row('blob.bin'))
    expect(await screen.findByText('No preview for this file')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Copy contents' })).toBeNull()
  })

  it.each([
    ['workspace.denied', 'This file is not shown here', false],
    ['workspace.unsafe', 'This item is not opened', false],
    ['workspace.not_found', 'No longer there', true],
    ['workspace.too_large', 'Too large to preview', false],
    ['workspace.unsupported', 'No preview for this file', false],
    [null, 'Could not load', true],
  ])('words a %s refusal by kind', async (code, title, retry) => {
    replies.set('workspace.files.read', () => {
      throw code ? refusal(code) : new Error('gateway hiccup')
    })
    const user = userEvent.setup()
    mount()
    await user.click(await row('notes.md'))
    expect(await screen.findByText(title)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' }) !== null).toBe(retry)
    if (!code) {
      expect(screen.getByText('gateway hiccup')).toBeInTheDocument()
      const before = calls('workspace.files.read').length
      await user.click(screen.getByRole('button', { name: 'Try again' }))
      await waitFor(() => expect(calls('workspace.files.read').length).toBe(before + 1))
    }
  })

  it('reloads one file on request', async () => {
    const user = userEvent.setup()
    mount()
    await user.click(await row('notes.md'))
    await screen.findByRole('heading', { name: 'Notes' })
    TEXT['notes.md'] = { ...TEXT['notes.md'], content: '# Notes, again' }
    await user.click(screen.getByRole('button', { name: 'Reload this file' }))
    expect(await screen.findByRole('heading', { name: 'Notes, again' })).toBeInTheDocument()
    TEXT['notes.md'] = { ...TEXT['notes.md'], content: '# Notes\n\nhello **there**' }
  })

  it('reacts to the workspace being invalidated after a write', async () => {
    mount()
    await row('notes.md')
    MAIN['']!.push(entry('todo.md', { type: 'file', kind: 'markdown' }))
    try {
      await act(() => client.invalidateQueries({ queryKey: ['workspace-files', 'main'] }))
      expect(await row('todo.md')).toBeInTheDocument()
    } finally {
      MAIN['']!.pop()
    }
  })
})

describe('download', () => {
  async function savedBlobs() {
    const blobs: Blob[] = []
    URL.createObjectURL = vi.fn((blob: Blob) => {
      blobs.push(blob)
      return 'blob:saved'
    })
    URL.revokeObjectURL = vi.fn()
    const names: string[] = []
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      names.push(this.download)
    })
    return { blobs, names }
  }

  function bytes(blob: Blob): Promise<Uint8Array> {
    return new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(new Uint8Array(reader.result as ArrayBuffer))
      reader.onerror = () => reject(reader.error)
      reader.readAsArrayBuffer(blob)
    })
  }

  it('saves an image fetched from its ticket, without credentials', async () => {
    const saved = await savedBlobs()
    const png = new Uint8Array([0x89, 0x50, 0x4e, 0x47])
    const fetchMock = vi.fn(async () => ({
      ok: true,
      status: 200,
      blob: async () => new Blob([png]),
    }))
    vi.stubGlobal('fetch', fetchMock)
    const user = userEvent.setup()
    mount()
    await user.click(await row('chart.png'))
    await screen.findByRole('img', { name: 'chart.png' })
    await user.click(screen.getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(saved.blobs).toHaveLength(1))
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/artifacts/download/conn-1/tchartpng', {
      credentials: 'omit',
    })
    expect(saved.names).toEqual(['chart.png'])
    expect(await bytes(saved.blobs[0]!)).toEqual(png)
    vi.unstubAllGlobals()
  })

  it('saves complete text from memory', async () => {
    const saved = await savedBlobs()
    const user = userEvent.setup()
    mount()
    await user.click(await row('data.json'))
    await waitFor(() => expect(document.querySelector('.files-code')).not.toBeNull())
    await user.click(screen.getByRole('button', { name: 'Download' }))
    expect(saved.names).toEqual(['data.json'])
    expect(new TextDecoder().decode(await bytes(saved.blobs[0]!))).toBe('{"a": 1}\n{"b": 2}\n')
  })

  it('is off with the reason for cut text and for a file with no preview', async () => {
    const saved = await savedBlobs()
    const user = userEvent.setup()
    mount()
    await user.click(await row('big.log'))
    await screen.findByRole('note')
    const cut = screen.getByRole('button', { name: 'Download' })
    expect(cut).toHaveAttribute('aria-disabled', 'true')
    expect(cut).toHaveAttribute(
      'title',
      'Download is off: only the first 1.0 MB of this file was read',
    )
    await user.click(cut)
    await user.click(screen.getByRole('button', { name: 'Back to files' }))
    await user.click(await row('blob.bin'))
    await screen.findByText('No preview for this file')
    const binary = screen.getByRole('button', { name: 'Download' })
    expect(binary).toHaveAttribute('title', 'Download is off for this kind of file')
    await user.click(binary)
    expect(saved.blobs).toHaveLength(0)
  })

  function mintedTickets() {
    let minted = 0
    replies.set('workspace.files.download', ({ path = '' }) => {
      minted += 1
      return {
        url: `/api/v1/artifacts/download/conn-1/t${minted}`,
        kind: 'image',
        name: path.split('/').pop(),
        mime: 'image/png',
        size: 4,
        expiresAt: Date.now() + 300_000,
        ttlSeconds: 300,
      }
    })
  }
  const okFetch = () =>
    vi.fn(async (url: string) => ({
      url,
      ok: true,
      status: 200,
      blob: async () => new Blob([new Uint8Array([1])]),
    }))

  it('reuses the ticket in hand while it is good', async () => {
    await savedBlobs()
    mintedTickets()
    const fetchMock = okFetch()
    vi.stubGlobal('fetch', fetchMock)
    const user = userEvent.setup()
    mount()
    await user.click(await row('chart.png'))
    await screen.findByRole('img', { name: 'chart.png' })
    await user.click(screen.getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    expect(fetchMock.mock.calls[0]![0]).toBe('/api/v1/artifacts/download/conn-1/t1')
    expect(calls('workspace.files.download')).toHaveLength(1)
    vi.unstubAllGlobals()
  })

  it('renews a ticket that is past or near its expiry before downloading', async () => {
    const saved = await savedBlobs()
    mintedTickets()
    const fetchMock = okFetch()
    vi.stubGlobal('fetch', fetchMock)
    const user = userEvent.setup()
    mount()
    await user.click(await row('chart.png'))
    await screen.findByRole('img', { name: 'chart.png' })
    // The file stays open past most of the ticket's five minutes.
    const start = Date.now()
    vi.spyOn(Date, 'now').mockReturnValue(start + 290_000)
    await user.click(screen.getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(saved.names).toEqual(['chart.png']))
    expect(calls('workspace.files.download')).toHaveLength(2)
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/v1/artifacts/download/conn-1/t2',
    ])
    // The picture on screen is left alone (a PDF would start over on a new URL).
    expect(screen.getByRole('img', { name: 'chart.png' })).toHaveAttribute(
      'src',
      '/api/v1/artifacts/download/conn-1/t1',
    )
    vi.unstubAllGlobals()
  })

  it('a failed download can be tried again, on a new ticket', async () => {
    const saved = await savedBlobs()
    mintedTickets()
    const fetchMock = vi.fn(async (url: string) =>
      url.endsWith('/t1')
        ? { ok: false, status: 410, blob: async () => new Blob([]) }
        : { ok: true, status: 200, blob: async () => new Blob([new Uint8Array([1])]) },
    )
    vi.stubGlobal('fetch', fetchMock)
    const user = userEvent.setup()
    mount()
    await user.click(await row('chart.png'))
    await screen.findByRole('img', { name: 'chart.png' })
    await user.click(screen.getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not download chart.png'))
    expect(saved.names).toEqual([])
    await waitFor(() =>
      expect(screen.getByRole('button', { name: 'Download' })).not.toHaveAttribute('aria-disabled'),
    )
    await user.click(screen.getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(saved.names).toEqual(['chart.png']))
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/v1/artifacts/download/conn-1/t1',
      '/api/v1/artifacts/download/conn-1/t2',
    ])
    vi.unstubAllGlobals()
  })

  it('keeps downloading on the newest good ticket, never on one a download failed on', async () => {
    const saved = await savedBlobs()
    mintedTickets()
    // The ticket on screen dies early, while it looks to have time left.
    const fetchMock = vi.fn(async (url: string) =>
      url.endsWith('/t1')
        ? { ok: false, status: 410, blob: async () => new Blob([]) }
        : { ok: true, status: 200, blob: async () => new Blob([new Uint8Array([1])]) },
    )
    vi.stubGlobal('fetch', fetchMock)
    const user = userEvent.setup()
    mount()
    await user.click(await row('chart.png'))
    await screen.findByRole('img', { name: 'chart.png' })
    const download = screen.getByRole('button', { name: 'Download' })
    const settled = () => waitFor(() => expect(download).not.toHaveAttribute('aria-disabled'))
    await user.click(download)
    await waitFor(() => expect(toast.error).toHaveBeenCalledTimes(1))
    await settled()
    await user.click(download)
    await waitFor(() => expect(saved.names).toHaveLength(1))
    await settled()
    await user.click(download)
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3))
    await waitFor(() => expect(saved.names).toHaveLength(2))
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
      '/api/v1/artifacts/download/conn-1/t1',
      '/api/v1/artifacts/download/conn-1/t2',
      '/api/v1/artifacts/download/conn-1/t2',
    ])
    expect(toast.error).toHaveBeenCalledTimes(1)
    expect(calls('workspace.files.download')).toHaveLength(2)
    vi.unstubAllGlobals()
  })

  it('reports a failed download', async () => {
    await savedBlobs()
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: false, status: 410, blob: async () => new Blob([]) })),
    )
    const user = userEvent.setup()
    mount()
    await user.click(await row('chart.png'))
    await screen.findByRole('img', { name: 'chart.png' })
    await user.click(screen.getByRole('button', { name: 'Download' }))
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not download chart.png'))
    vi.unstubAllGlobals()
  })
})

describe('file ages', () => {
  it('reads `now` for a fresh file and moves on with the 30-second tick while active', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const start = Date.now()
    replies.set('workspace.files.list', () => ({
      path: '',
      entries: [entry('todo.md', { type: 'file', kind: 'markdown', mtimeMs: start - 10_000 })],
      total: 1,
    }))
    const view = mount()
    const todo = await row('todo.md')
    const age = todo.querySelector('.files-row__age')
    expect(age).toHaveTextContent('now')
    expect(age).toHaveAttribute('data-fresh', 'true')
    await act(async () => {
      vi.advanceTimersByTime(AGE_TICK_MS * 2 + 1_000)
    })
    expect(age).toHaveTextContent('1m')
    expect(age).not.toHaveAttribute('data-fresh')

    view.update({ active: false })
    await act(async () => {
      vi.advanceTimersByTime(AGE_TICK_MS * 4)
    })
    expect(age).toHaveTextContent('1m')
  })
})
