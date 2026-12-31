import { readFileSync } from 'node:fs'
import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { type Approval } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { renderWeb } from '@/test/render-web'
import { ApprovalCard } from './ApprovalTray'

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
      'a program over the API',
      ask({ toolName: 'deploy', agent: '', sessionKey: '', params: { requestedVia: 'rpc' } }),
      'A connected program wants to use deploy',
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

describe('the command', () => {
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
  const css = readFileSync('src/web/styles/request.css', 'utf8')
  const answers = () =>
    [...document.querySelectorAll<HTMLElement>('.req-acts > button')].map((b) => ({
      act: b.dataset.act!,
      name: b.textContent,
    }))
  /** The place request.css gives an answer where they stand in columns. */
  const placeOf = (act: string) =>
    Number(new RegExp(`\\[data-act='${act}'\\][^{}]*\\{\\s*--req-place: (\\d)`).exec(css)![1])
  const inColumns = () =>
    answers()
      .sort((a, b) => placeOf(a.act) - placeOf(b.act))
      .map((a) => a.name)

  it('allows at the start and refuses at the end of one row; in columns, refusing comes first', () => {
    renderWeb(<ApprovalCard item={ask()} />)
    expect(answers().map((a) => a.name)).toEqual([
      'Allow once',
      'Always allow',
      'Add a reason',
      'Deny',
    ])
    expect(inColumns()).toEqual(['Deny', 'Allow once', 'Add a reason', 'Always allow'])
  })

  it('has one place for each answer in columns, whatever is offered', () => {
    renderWeb(<ApprovalCard item={ask({ permissionMode: 'ask' })} />)
    expect(inColumns()).toEqual([
      'Deny',
      'Allow once',
      'Add a reason',
      'Always allow',
      'Allow and switch to Auto',
    ])
  })

  // What request.css does with that count: two by two, three by three, or two and three.
  it.each<[string, Partial<Approval>, number]>([
    ['a command', {}, 4],
    ['a command in Ask mode', { permissionMode: 'ask' }, 5],
    ['a once-only request', { onceOnly: true }, 3],
    ['a plugin', { namespace: 'plugin' }, 2],
  ])('counts the answers, so that none stands alone in its row: %s', async (_, extra, count) => {
    const user = userEvent.setup()
    renderWeb(<ApprovalCard item={ask(extra)} />)
    const row = document.querySelector<HTMLElement>('.req-acts')!
    expect(row.children).toHaveLength(count)
    expect(row.dataset.count).toBe(String(count))
    const why = screen.queryByRole('button', { name: 'Add a reason' })
    if (!why) return
    await user.click(why)
    expect(row.dataset.count).toBe(String(count - 1))
    for (const odd of ['3', '5']) expect(css).toContain(`.req-acts[data-count='${odd}']`)
  })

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
