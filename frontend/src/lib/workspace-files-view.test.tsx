import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { RpcContext } from '@/app/providers'
import { FakeRpc } from '@/test/fake-rpc'
import type { FileEntry, Listing } from './workspace-files'
import { listingKey, useFileTicket } from './workspace-files-queries'
import {
  EMPTY_VIEW,
  filesPanes,
  filesViewKey,
  revealHandled,
  resetFilesForTests,
  showPathPatch,
  toggleFolder,
  useFilePreview,
  useFilesView,
  visibleEntries,
  type FilesReveal,
  type FilesView,
} from './workspace-files-view'

beforeEach(resetFilesForTests)

const file = (path: string, extra: Partial<FileEntry> = {}): FileEntry => ({
  name: path.split('/').at(-1)!,
  path,
  type: 'file',
  openable: true,
  ...extra,
})
const dir = (path: string): FileEntry => ({ ...file(path), type: 'directory' })
const listing = (path: string, entries: FileEntry[], extra: Partial<Listing> = {}): Listing => ({
  path,
  entries,
  truncated: false,
  total: entries.length,
  exists: true,
  ...extra,
})
const view = (patch: Partial<FilesView> = {}): FilesView => ({ ...EMPTY_VIEW, ...patch })

describe('files view transitions', () => {
  it('collapsing a folder closes the folders opened beneath it', () => {
    const open = view({ expanded: ['src', 'src/lib', 'src/lib/x', 'srcs', 'docs'] })
    const closed = { ...open, ...toggleFolder(open, 'src') }
    expect(closed.expanded).toEqual(['srcs', 'docs'])
    // Reopened, it is open alone.
    expect(toggleFolder(closed, 'src').expanded).toEqual(['srcs', 'docs', 'src'])
  })

  it('reveals a file with its folders open and the filter cleared', () => {
    expect(showPathPatch(view({ query: 'zz', expanded: ['docs'] }), 'report/q3/a.md')).toEqual({
      expanded: ['docs', 'report', 'report/q3'],
      query: '',
      mode: 'file',
      selected: 'report/q3/a.md',
    })
  })

  it('reveals a folder in the tree beside the file that is showing', () => {
    const patch = showPathPatch(view({ selected: 'a.md', mode: 'file' }), 'src/lib', 'directory')
    expect(patch).toEqual({ expanded: ['src', 'src/lib'], query: '', mode: 'tree' })
    expect(showPathPatch(view(), '', 'directory')).toEqual({
      expanded: [],
      query: '',
      mode: 'tree',
    })
  })

  it('draws one pane or two', () => {
    expect(filesPanes({ split: true, mode: 'tree', selectedIsFile: false })).toEqual({
      showTree: true,
      showViewer: false,
    })
    expect(filesPanes({ split: true, mode: 'tree', selectedIsFile: true })).toEqual({
      showTree: true,
      showViewer: true,
    })
    expect(filesPanes({ split: false, mode: 'file', selectedIsFile: true })).toEqual({
      showTree: false,
      showViewer: true,
    })
    expect(filesPanes({ split: false, mode: 'tree', selectedIsFile: true })).toEqual({
      showTree: true,
      showViewer: false,
    })
  })

  it('keys a view by session and agent', () => {
    expect(filesViewKey('s1', 'main')).not.toBe(filesViewKey('s1', 'research'))
    expect(filesViewKey(null, 'main')).toBe(filesViewKey('', 'main'))
  })
})

describe('the filter', () => {
  const client = new QueryClient()
  client.setQueryData(listingKey('main', ''), listing('', [dir('src'), dir('docs'), file('a.md')]))
  client.setQueryData(listingKey('main', 'src'), listing('src', [dir('src/lib'), file('src/x.py')]))
  client.setQueryData(
    listingKey('main', 'src/lib'),
    listing('src/lib', [file('src/lib/report.py')]),
  )
  client.setQueryData(listingKey('main', 'docs'), listing('docs', [file('docs/guide.md')]))
  const root = client.getQueryData<Listing>(listingKey('main', ''))!.entries
  const names = (entries: FileEntry[]) => entries.map((e) => e.path)

  it('shows everything without a filter', () => {
    expect(names(visibleEntries(client, 'main', root, ' ', new Set()))).toEqual([
      'src',
      'docs',
      'a.md',
    ])
  })

  it('keeps an open folder only when what is loaded of it holds a match', () => {
    const open = new Set(['src', 'src/lib', 'docs'])
    expect(names(visibleEntries(client, 'main', root, 'REPORT', open))).toEqual(['src'])
    expect(names(visibleEntries(client, 'main', root, 'guide', open))).toEqual(['docs'])
    expect(names(visibleEntries(client, 'main', root, 'a.md', open))).toEqual(['a.md'])
    // A closed folder that does not match is not searched.
    expect(names(visibleEntries(client, 'main', root, 'report', new Set(['docs'])))).toEqual([])
  })

  it('drops an open folder the gateway refused, which can hold no match, and keeps one that failed', async () => {
    const refused = Object.assign(new Error('hidden'), { details: { code: 'workspace.denied' } })
    await client.prefetchQuery({
      queryKey: listingKey('main', 'secret'),
      queryFn: () => Promise.reject(refused),
      retry: false,
    })
    await client.prefetchQuery({
      queryKey: listingKey('main', 'flaky'),
      queryFn: () => Promise.reject(new Error('timed out')),
      retry: false,
    })
    const entries = [dir('secret'), dir('flaky')]
    const open = new Set(['secret', 'flaky'])
    expect(names(visibleEntries(client, 'main', entries, 'x', open))).toEqual(['flaky'])
    // Without a filter it is shown, with its refusal.
    expect(names(visibleEntries(client, 'main', entries, '', open))).toEqual(['secret', 'flaky'])
  })

  it('drops a folder refused since it was listed: its old listing no longer counts', async () => {
    const fresh = new QueryClient()
    const key = listingKey('main', 'gone')
    let answer: () => Promise<Listing> = async () => listing('gone', [file('gone/x.md')])
    const fetchIt = () => fresh.fetchQuery({ queryKey: key, queryFn: () => answer(), retry: false })
    await fetchIt()
    const entries = [dir('gone')]
    const open = new Set(['gone'])
    expect(names(visibleEntries(fresh, 'main', entries, 'x', open))).toEqual(['gone'])

    // The gateway now refuses it; the cache still holds the listing beside the refusal.
    const refused = Object.assign(new Error('hidden'), { details: { code: 'workspace.denied' } })
    answer = () => Promise.reject(refused)
    await fetchIt().catch(() => undefined)
    expect(fresh.getQueryData(key)).toBeDefined()
    expect(names(visibleEntries(fresh, 'main', entries, 'x', open))).toEqual([])

    // A failure that is not a refusal keeps what was listed: a retry may find it again.
    answer = () => Promise.reject(new Error('timed out'))
    await fetchIt().catch(() => undefined)
    expect(names(visibleEntries(fresh, 'main', entries, 'x', open))).toEqual(['gone'])
  })

  it('keeps an open folder whose contents are not loaded yet', () => {
    const entries = [dir('later')]
    expect(names(visibleEntries(client, 'main', entries, 'x', new Set(['later'])))).toEqual([
      'later',
    ])
  })
})

function filesRpc(listings: Record<string, unknown>, reads: Record<string, unknown> = {}) {
  return new FakeRpc()
    .handle('workspace.files.list', (p: { path?: string }) => {
      const found = listings[p.path ?? '']
      if (found instanceof Error) throw found
      if (!found)
        throw Object.assign(new Error('gone'), { details: { code: 'workspace.not_found' } })
      return { path: p.path ?? '', ...(found as object) }
    })
    .handle('workspace.files.read', (p: { path: string }) => ({
      path: p.path,
      ...(reads[p.path] as object),
    }))
    .handle('workspace.files.download', (p: { path: string }) => ({
      url: `/api/v1/artifacts/download/t1/${p.path.replace(/\W/g, '_')}`,
      kind: 'image',
      name: p.path,
      mime: 'image/png',
      size: 9,
    }))
}

const wire = (path: string, type = 'file', extra: Record<string, unknown> = {}) => ({
  name: path.split('/').at(-1),
  path,
  type,
  openable: true,
  ...extra,
})

const LISTINGS = {
  '': { entries: [wire('report', 'directory'), wire('README.md', 'file', { kind: 'markdown' })] },
  report: { entries: [wire('report/q3', 'directory'), wire('report/q3.md', 'file')] },
  'report/q3': { entries: [wire('report/q3/a.md', 'file')] },
}

function wrapperFor(rpc: FakeRpc) {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: 0 }, mutations: { retry: false } },
  })
  const wrapper = ({ children }: { children: ReactNode }) => (
    <RpcContext.Provider value={rpc.asClient()}>
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    </RpcContext.Provider>
  )
  return { wrapper, queryClient }
}

function setupView(rpc: FakeRpc, agentId = 'main', reveal: FilesReveal | null = null) {
  const { wrapper } = wrapperFor(rpc)
  const onFolderShown = vi.fn()
  const hook = renderHook(
    (p: { agentId: string; reveal: FilesReveal | null }) =>
      useFilesView(filesViewKey('s1', p.agentId), p.agentId, p.reveal, { onFolderShown }),
    { wrapper, initialProps: { agentId, reveal } },
  )
  return { ...hook, onFolderShown }
}

describe('useFilesView', () => {
  it('lists the root of the agent’s workspace and tells missing from empty', async () => {
    const ready = setupView(filesRpc(LISTINGS))
    expect(ready.result.current.rootPhase).toBe('loading')
    await waitFor(() => expect(ready.result.current.rootPhase).toBe('ready'))

    const missing = setupView(filesRpc({ '': { entries: [], exists: false } }))
    await waitFor(() => expect(missing.result.current.rootPhase).toBe('missing'))
    const empty = setupView(filesRpc({ '': { entries: [] } }))
    await waitFor(() => expect(empty.result.current.rootPhase).toBe('empty'))

    const old = setupView(
      filesRpc({ '': Object.assign(new Error('x'), { code: 'METHOD_NOT_FOUND' }) }),
    )
    await waitFor(() => expect(old.result.current.rootPhase).toBe('outdated'))
    expect(old.result.current.rootFailure).toBe('outdated')
    const denied = setupView(
      filesRpc({ '': Object.assign(new Error('no'), { details: { code: 'workspace.denied' } }) }),
    )
    await waitFor(() => expect(denied.result.current.rootPhase).toBe('error'))
    expect(denied.result.current.rootFailure).toBe('denied')
  })

  it('carries the agent id on every request', async () => {
    const rpc = filesRpc(LISTINGS)
    const { result } = setupView(rpc, 'research')
    await waitFor(() => expect(result.current.rootPhase).toBe('ready'))
    expect(rpc.callsTo('workspace.files.list')).toEqual([{ path: '', agentId: 'research' }])
  })

  it('reveals a file: folders opened, filter cleared, file in front', async () => {
    const { result, rerender, onFolderShown } = setupView(filesRpc(LISTINGS))
    await waitFor(() => expect(result.current.rootPhase).toBe('ready'))
    act(() => result.current.setQuery('zz'))
    rerender({ agentId: 'main', reveal: { path: 'report/q3.md', nonce: 1 } })
    await waitFor(() => expect(result.current.view.selected).toBe('report/q3.md'))
    expect(result.current.view).toMatchObject({ expanded: ['report'], query: '', mode: 'file' })
    expect(result.current.selectedIsFile).toBe(true)
    expect(result.current.selectedEntry?.path).toBe('report/q3.md')
    expect(onFolderShown).not.toHaveBeenCalled()
  })

  it('reveals a folder: opened in the tree and handed to the view to focus, once per nonce', async () => {
    const { result, rerender, onFolderShown } = setupView(filesRpc(LISTINGS))
    await waitFor(() => expect(result.current.rootPhase).toBe('ready'))
    rerender({ agentId: 'main', reveal: { path: 'report/q3', nonce: 1 } })
    await waitFor(() => expect(onFolderShown).toHaveBeenCalledWith('report/q3'))
    expect(result.current.view).toMatchObject({
      expanded: ['report', 'report/q3'],
      mode: 'tree',
      selected: null,
    })
    // The same request again changes nothing; a new nonce asks again.
    act(() => result.current.toggle('report'))
    rerender({ agentId: 'main', reveal: { path: 'report/q3', nonce: 1 } })
    expect(result.current.view.expanded).toEqual([])
    rerender({ agentId: 'main', reveal: { path: 'report/q3', nonce: 2 } })
    await waitFor(() => expect(result.current.view.expanded).toEqual(['report', 'report/q3']))
    expect(onFolderShown).toHaveBeenCalledTimes(2)
  })

  it('says a reveal is on its way until its folder answered', async () => {
    let answer!: () => void
    const rpc = filesRpc(LISTINGS)
    const list = rpc.handlers.get('workspace.files.list')!
    rpc.handle('workspace.files.list', (p: Record<string, unknown>) =>
      p.path === 'report'
        ? new Promise((resolve) => {
            answer = () => resolve(list(p))
          })
        : list(p),
    )
    const { result } = setupView(rpc, 'main', { path: 'report/q3.md', nonce: 1 })
    expect(result.current.revealPending).toBe(true)
    await waitFor(() => expect(answer).toBeDefined())
    expect(result.current.revealPending).toBe(true)
    await act(async () => answer())
    await waitFor(() => expect(result.current.view.selected).toBe('report/q3.md'))
    expect(result.current.revealPending).toBe(false)
  })

  it('says nothing is on its way to replace the file for a listed folder or the file itself', async () => {
    const { wrapper } = wrapperFor(filesRpc(LISTINGS))
    const pending: boolean[] = []
    const { result, rerender } = renderHook(
      (p: { reveal: FilesReveal | null }) => {
        const files = useFilesView(filesViewKey('s1', 'main'), 'main', p.reveal)
        pending.push(files.revealPending)
        return files
      },
      { wrapper, initialProps: { reveal: null as FilesReveal | null } },
    )
    await waitFor(() => expect(result.current.rootPhase).toBe('ready'))
    act(() => result.current.openFile({ path: 'README.md' }))
    pending.length = 0
    // The root lists `report` as a folder: it opens beside the file.
    rerender({ reveal: { path: 'report', nonce: 1 } })
    rerender({ reveal: { path: '', nonce: 2 } })
    rerender({ reveal: { path: 'README.md', nonce: 3 } })
    expect(pending).not.toContain(true)
    expect(result.current.view.selected).toBe('README.md')
  })

  it('never replays a handled request in a view mounted again', async () => {
    const rpc = filesRpc(LISTINGS)
    const reveal = { path: 'report/q3', nonce: 1 }
    const first = setupView(rpc, 'main', reveal)
    await waitFor(() => expect(first.onFolderShown).toHaveBeenCalledWith('report/q3'))
    expect(revealHandled(reveal)).toBe(true)
    first.unmount()

    const again = setupView(rpc, 'main', reveal)
    await waitFor(() => expect(again.result.current.rootPhase).toBe('ready'))
    expect(again.onFolderShown).not.toHaveBeenCalled()
  })

  it('takes a request with a nonce it has seen when it is for another view', async () => {
    const { result, rerender, onFolderShown } = setupView(filesRpc(LISTINGS))
    await waitFor(() => expect(result.current.rootPhase).toBe('ready'))
    rerender({ agentId: 'main', reveal: { path: 'report/q3', nonce: 1 } })
    await waitFor(() => expect(onFolderShown).toHaveBeenCalledTimes(1))
    // Another agent's view in the same mount: its first request may carry nonce 1 too.
    rerender({ agentId: 'research', reveal: { path: 'report/q3', nonce: 1 } })
    await waitFor(() => expect(onFolderShown).toHaveBeenCalledTimes(2))
  })

  it('collapses a folder with its descendants', async () => {
    const { result } = setupView(filesRpc(LISTINGS))
    await waitFor(() => expect(result.current.rootPhase).toBe('ready'))
    act(() => result.current.toggle('report'))
    act(() => result.current.toggle('report/q3'))
    expect(result.current.expanded).toEqual(new Set(['report', 'report/q3']))
    act(() => result.current.toggle('report'))
    act(() => result.current.toggle('report'))
    expect(result.current.view.expanded).toEqual(['report'])
  })

  it('says when the filter matches nothing at the root and no folder is open', async () => {
    const { result } = setupView(filesRpc(LISTINGS))
    await waitFor(() => expect(result.current.rootPhase).toBe('ready'))
    act(() => result.current.setQuery('readme'))
    expect(result.current.noMatches).toBe(false)
    act(() => result.current.setQuery(' nothing '))
    expect(result.current.noMatches).toBe(true)
    act(() => result.current.toggle('report'))
    expect(result.current.noMatches).toBe(false)
  })

  it('keeps each agent’s view apart, and refreshes from the gateway', async () => {
    const rpc = filesRpc(LISTINGS)
    const { result, rerender } = setupView(rpc)
    await waitFor(() => expect(result.current.rootPhase).toBe('ready'))
    act(() => result.current.openFile({ path: 'README.md' }))
    rerender({ agentId: 'research', reveal: null })
    expect(result.current.view.selected).toBeNull()
    rerender({ agentId: 'main', reveal: null })
    expect(result.current.view.selected).toBe('README.md')

    await waitFor(() => expect(result.current.root.isFetching).toBe(false))
    const before = rpc.callsTo('workspace.files.list').length
    act(() => result.current.refresh())
    await waitFor(() => expect(rpc.callsTo('workspace.files.list').length).toBeGreaterThan(before))
    expect(rpc.callsTo('workspace.files.list').at(-1)).toEqual({ path: '', agentId: 'main' })
    act(() => result.current.showTree())
    expect(result.current.view.mode).toBe('tree')
  })
})

describe('useFilePreview', () => {
  function setupPreview(rpc: FakeRpc, path: string, entry?: FileEntry) {
    const { wrapper } = wrapperFor(rpc)
    return renderHook(() => useFilePreview('main', path, entry), { wrapper })
  }

  it('reads text, and counts the lines of a complete file', async () => {
    const rpc = filesRpc(LISTINGS, {
      'a.py': { kind: 'code', language: 'python', previewable: true, size: 12, content: 'a\nb\n' },
    })
    const { result } = setupPreview(rpc, 'a.py')
    await waitFor(() => expect(result.current.result).toBeDefined())
    expect(result.current).toMatchObject({
      byTicket: false,
      kind: 'code',
      completeText: 'a\nb\n',
      lineCount: 2,
      failure: null,
    })
    expect(rpc.callsTo('workspace.files.download')).toEqual([])
  })

  /** Files whose every ticket is a new one. */
  function mintingRpc() {
    let minted = 0
    const rpc = filesRpc(LISTINGS).handle('workspace.files.download', () => {
      minted += 1
      return {
        url: `/api/v1/artifacts/download/c1/t${minted}`,
        kind: 'image',
        name: 'chart.png',
        mime: 'image/png',
        size: 9,
      }
    })
    return { rpc, minted: () => minted }
  }

  it('hands Download the ticket in hand while it has time left, else a new one', async () => {
    const { rpc } = mintingRpc()
    const entry = { ...(wire('chart.png', 'file', { kind: 'image' }) as FileEntry) }
    const { result } = setupPreview(rpc, 'chart.png', entry)
    await waitFor(() => expect(result.current.ticket.data).toBeDefined())
    const shown = result.current.ticket.data
    expect(await result.current.downloadTicket()).toBe(shown)
    expect(rpc.callsTo('workspace.files.download')).toHaveLength(1)

    // A download failed on it: a new one, which is the one handed out from then on.
    act(() => result.current.ticketFailed(shown!))
    const renewed = await result.current.downloadTicket()
    expect(renewed).not.toBe(shown)
    expect(rpc.callsTo('workspace.files.download')).toHaveLength(2)
    expect(await result.current.downloadTicket()).toBe(renewed)
    expect(rpc.callsTo('workspace.files.download')).toHaveLength(2)

    // Near the end of its five minutes: a new one, and the preview keeps its own.
    const now = Date.now()
    vi.spyOn(Date, 'now').mockReturnValue(now + 4.5 * 60_000)
    await result.current.downloadTicket()
    expect(rpc.callsTo('workspace.files.download')).toHaveLength(3)
    expect(result.current.ticket.data).toBe(shown)
    vi.restoreAllMocks()
  })

  it('mints a new ticket for a file opened again after the gateway reconnected', async () => {
    const { rpc, minted } = mintingRpc()
    const { wrapper } = wrapperFor(rpc)
    const { result, rerender } = renderHook(
      (p: { path: string }) => useFileTicket('main', p.path, true),
      { wrapper, initialProps: { path: 'chart.png' } },
    )
    await waitFor(() => expect(result.current.data?.url).toMatch(/t1$/))
    rerender({ path: 'photo.png' })
    await waitFor(() => expect(result.current.data?.url).toMatch(/t2$/))

    // A new connection: every ticket minted on the old one is dead.
    act(() => rpc.emit('_hello'))
    // The one on screen is left alone: what it drew needs no new ticket.
    expect(minted()).toBe(2)
    expect(result.current.data?.url).toMatch(/t2$/)

    // The file looked at before is asked for again: never its dead ticket.
    rerender({ path: 'chart.png' })
    await waitFor(() => expect(result.current.data?.url).toMatch(/t3$/))
    expect(result.current.data?.url).not.toMatch(/t1$/)
  })

  it('hands Download a newer ticket on screen over an older one it asked for', async () => {
    const { rpc, minted } = mintingRpc()
    const entry = { ...(wire('chart.png', 'file', { kind: 'image' }) as FileEntry) }
    const { result } = setupPreview(rpc, 'chart.png', entry)
    const url = (n: number) => `/api/v1/artifacts/download/c1/t${n}`
    await waitFor(() => expect(result.current.ticket.data?.url).toBe(url(1)))
    act(() => result.current.ticketFailed(result.current.ticket.data!))
    expect((await result.current.downloadTicket()).url).toBe(url(2))
    // The preview reads its ticket again (a Reload): the newest is the one on screen.
    act(() => result.current.refresh())
    await waitFor(() => expect(result.current.ticket.data?.url).toBe(url(3)))
    expect((await result.current.downloadTicket()).url).toBe(url(3))
    expect(minted()).toBe(3)
  })

  it('does not offer a cut file as complete text', async () => {
    const rpc = filesRpc(LISTINGS, {
      'big.log': { kind: 'text', previewable: true, truncated: true, size: 3e6, content: 'x\n' },
    })
    const { result } = setupPreview(rpc, 'big.log')
    await waitFor(() => expect(result.current.result).toBeDefined())
    expect(result.current.completeText).toBeNull()
    expect(result.current.lineCount).toBe(0)
  })

  it('fetches a listed image by ticket without reading it', async () => {
    const rpc = filesRpc(LISTINGS)
    const { result } = setupPreview(rpc, 'chart.png', file('chart.png', { kind: 'image', size: 9 }))
    await waitFor(() => expect(result.current.ticket.data).toBeDefined())
    expect(result.current.byTicket).toBe(true)
    expect(result.current.kind).toBe('image')
    expect(rpc.callsTo('workspace.files.read')).toEqual([])
    expect(rpc.callsTo('workspace.files.download')).toEqual([
      { path: 'chart.png', agentId: 'main' },
    ])
  })

  it('switches to a ticket when the read says the file is a PDF', async () => {
    const rpc = filesRpc(LISTINGS, {
      'a.pdf': { kind: 'pdf', previewable: false, reason: 'download', size: 9 },
    })
    const { result } = setupPreview(rpc, 'a.pdf')
    await waitFor(() => expect(result.current.ticket.data).toBeDefined())
    expect(result.current.byTicket).toBe(true)
    expect(result.current.kind).toBe('pdf')
  })

  it('reports the failure that decides the preview', async () => {
    const rpc = filesRpc(LISTINGS).handle('workspace.files.read', () => {
      throw Object.assign(new Error('too big'), { details: { code: 'workspace.too_large' } })
    })
    const { result } = setupPreview(rpc, 'huge.bin')
    await waitFor(() => expect(result.current.failure?.message).toBe('too big'))
  })
})
