import { act, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { WorkEvent, WorkStatusResult, WorkTicket } from '@/lib/protocol/work.generated'
import { ADD_AGENT, SIGN_IN } from '@/lib/github/setup-example'
import {
  approvalFor,
  CHANGE_HOLD_WORDS,
  changeHoldText,
  ERROR_WORDS,
  errorText,
  HOLD_WORDS,
  holdText,
  ticketWhy,
} from '@/lib/github/words'
import { coded, event, type FakeWork, move, status, T0, ticket } from '@/test/github-work'
import { useOperatorStanding } from '@/lib/operator-standing'
import { useAttentionPanel } from '~/stores/attention'
import { useDeviceAccess } from '~/stores/device-access'
import { useUi } from '~/stores/ui'
import {
  area,
  at,
  connection,
  gatewayStatus,
  GatewayRpc,
  listed,
  mount,
  open,
  resetStores,
  row,
  source,
  standing,
} from './test-utils'

const HIDDEN = '‮'

beforeEach(resetStores)
afterEach(() => vi.useRealTimers())

describe('the source', () => {
  it('is one quiet line while GitHub is being read', async () => {
    await open((work) => {
      work.status = status({
        lastOkAt: Date.now() - 3.5 * 60_000,
        nextPollAt: Date.now() + 6 * 60_000,
      })
    })
    expect(source()).toHaveAttribute('data-source', 'ready')
    expect(source()).toHaveAttribute('data-pace', 'reading')
    for (const text of [
      'Reading acme/site',
      'as @helper-bot',
      'agent helper',
      'mode observe',
      'read 3m ago',
      'next in 6m',
    ])
      expect(source()).toHaveTextContent(text)
    expect(within(source()!).queryByRole('heading')).toBeNull()
  })

  it.each([
    ['waits', { lastOkAt: Date.now() - 3_600_000 }, 'Waiting to read'],
    ['starts', { lastOkAt: null, nextPollAt: null }, 'Starting to read'],
  ])('does not say it reads while it %s', async (_name, extra, words) => {
    await open((work) => void (work.status = status(extra)))
    expect(source()).toHaveTextContent(words)
    expect(area('needs')).toHaveTextContent('No ticket needs you')
    expect(screen.queryByText('Nothing needs you')).toBeNull()
  })

  it.each(Object.entries(HOLD_WORDS))(
    'names %s in plain words with what to do about it',
    async (word, { setting, command, restart }) => {
      const state = word === 'disabled' ? 'off' : word === 'safe_mode' ? 'held' : 'blocked'
      await open((work) => {
        work.status = status({ state, reason: word, nextPollAt: null })
      })
      if (state === 'off') {
        expect(screen.getByRole('heading', { name: /Let people ask/ })).toBeVisible()
        return
      }
      const box = within(source()!)
      const said = holdText(word)
      expect(box.getByRole('heading', { name: said.title })).toBeVisible()
      expect(source()).toHaveTextContent(said.fix)
      if (setting) expect(box.getByText(setting).tagName).toBe('CODE')
      const approval = approvalFor(setting)
      const commands = [...source()!.querySelectorAll('.wsp-cmd__text')].map((c) => c.textContent)
      expect(commands).toEqual([
        ...(approval ? ['agentos config reload'] : []),
        ...(approval === 'restart' ? ['agentos gateway restart'] : []),
        ...(command ? [command] : []),
      ])
      expect(box.queryAllByRole('button', { name: 'Copy command' })).toHaveLength(commands.length)
      expect(source()).toHaveTextContent(
        restart
          ? 'Nothing is read, run or posted until it restarts.'
          : 'Nothing is read, run or posted until this is fixed.',
      )
    },
  )

  it.each(Object.entries(ERROR_WORDS))('explains a failed read: %s', async (word, { setting }) => {
    const lastError = word === 'internal' ? 'internal: KeyError' : `${word} (HTTP 403)`
    await open((work) => {
      work.status = status({
        state: 'failing',
        lastError,
        failures: 3,
        nextPollAt: Date.now() + 8 * 60_000,
      })
    })
    const said = errorText(word)
    expect(within(source()!).getByRole('heading', { name: said.title })).toBeVisible()
    expect(source()).toHaveTextContent(said.fix)
    if (setting) expect(within(source()!).getByText(setting)).toBeVisible()
    expect(within(source()!).getByText(lastError).tagName).toBe('CODE')
    expect(source()).toHaveTextContent('3 failed reads in a row')
    expect(source()).toHaveTextContent('next try in 8m')
  })

  it('leads from a held gateway to the list that explains it, as the app has no Health page', async () => {
    await open((work) => {
      work.status = status({ state: 'held', reason: 'safe_mode', nextPollAt: null })
    })
    await userEvent.click(
      within(source()!).getByRole('button', { name: 'Open “Needs you” in the toolbar' }),
    )
    expect(useAttentionPanel.getState().open).toBe(true)
  })

  it('shows a word it does not know instead of hiding it, and calls itself a version', async () => {
    await open((work) => {
      work.status = status({ state: 'blocked', reason: 'moon_phase', nextPollAt: null })
    })
    expect(within(source()!).getByText('moon_phase')).toBeVisible()
    expect(source()).toHaveTextContent('a reason this version does not know')
    expect(source()).not.toHaveTextContent(/console/i)
  })

  it('takes "Reading" back when the gateway stops answering about its state', async () => {
    const { work } = await open()
    expect(await screen.findByText('Nothing needs you')).toBeVisible()
    work.rpc.handle('work.status', () => {
      throw coded('INTERNAL', 'the database is locked')
    })
    act(() => work.change('source'))
    expect(await screen.findByText('No ticket needs you')).toBeVisible()
    expect(source()).toHaveTextContent('Last known: acme/site')
    expect(screen.getByRole('alert')).toHaveTextContent('the database is locked')
  })
})

describe('while it is off', () => {
  const off = () => status({ state: 'off', reason: 'disabled', repo: null, nextPollAt: null })

  it('shows the four steps, and that the page cannot save them', async () => {
    const copied = vi.fn(() => Promise.resolve())
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText: copied } })
    await open((work) => void (work.status = off()))
    const setup = source()!
    expect(within(setup).getAllByRole('heading', { level: 3 })).toHaveLength(4)
    expect(setup).toHaveTextContent('This page cannot save it.')
    expect(within(setup).getByRole('link', { name: /full guide/ })).toHaveAttribute(
      'href',
      'https://github.com/use-agent-os/agent-os/blob/main/docs/github-work.md',
    )
    await act(async () =>
      within(setup).getByRole('button', { name: 'Copy the example config' }).click(),
    )
    vi.unstubAllGlobals()
    expect(copied).toHaveBeenCalledWith(expect.stringContaining('repo = "acme/site"'))
    // Nothing happened yet: nothing is listed, and nothing is claimed.
    expect(area('tickets')).toBeNull()
    expect(screen.queryByText('Nothing needs you')).toBeNull()
  })

  it('leaves the comments of the example commands out of a selection', async () => {
    await open((work) => void (work.status = off()))
    const comments = [...document.querySelectorAll('.ghv-code__comment')].map((c) => c.textContent)
    expect(comments).toHaveLength(3)
    for (const comment of comments) expect(comment).toMatch(/^\s+# /)
    const lines = [...document.querySelectorAll('.ghv-code__line')].map((line) => line.textContent)
    expect(lines).toEqual([...SIGN_IN, ...ADD_AGENT].map((line) => `${line}\n`))
  })

  it('keeps what happened readable after it was turned off again', async () => {
    await open((work) => {
      work.status = off()
      work.tickets = [ticket(7)]
    })
    await waitFor(() => expect(listed()).toEqual(['t7']))
  })
})

describe('tickets', () => {
  it('lead with what needs you, then the others by stage, and are counted in the head', async () => {
    await open((work) => {
      work.tickets = [
        ticket(1, { stage: 'stopped', endedAt: T0 + 5000 }),
        ticket(2, { stage: 'needs_you', stageReason: 'timed_out', replyUrl: null }),
        ticket(3),
        ticket(4, { stage: 'queued', attempt: 0, replyUrl: null }),
        ticket(5, { stage: 'running', replyUrl: null }),
        ticket(6, { stage: 'replying', replyUrl: null }),
        ticket(7, { stage: 'needs_you', stageReason: 'run_failed', replyUrl: null }),
      ]
    })
    await waitFor(() => expect(listed()).toEqual(['t7', 't2', 't5', 't6', 't4', 't3', 't1']))
    expect(within(area('needs')!).getByRole('heading', { name: 'Needs you' })).toBeVisible()
    expect(area('needs')).toHaveTextContent('Ask again in the thread to start another run.')
    expect(screen.getByText('2 need you')).toBeVisible()
    for (const name of ['Working 3', 'Answered 1', 'Stopped 1'])
      expect(within(area('tickets')!).getByRole('heading', { name })).toBeVisible()
    for (const [before, after] of [
      ['needs', 'tickets'],
      ['tickets', 'decisions'],
    ] as const)
      expect(
        area(before)!.compareDocumentPosition(area(after)!) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy()
  })

  it('are filtered through the address, without what needs you', async () => {
    await open((work) => {
      work.tickets = [
        ticket(1, { stage: 'needs_you', stageReason: 'no_answer' }),
        ticket(2),
        ticket(3, { stage: 'stopped', endedAt: T0 }),
      ]
    })
    await userEvent.click(screen.getByRole('radio', { name: 'Stopped' }))
    await waitFor(() => expect(listed()).toEqual(['t1', 't3']))
    expect(at.path).toBe('/github?show=stopped')
    await userEvent.click(screen.getByRole('radio', { name: 'Working' }))
    expect(await screen.findByText('No run is waiting or going')).toBeVisible()
  })

  it('say of a change that waits why changes are held, and what to do', async () => {
    await open((work) => {
      work.tickets = [ticket(7, { stage: 'queued', stageReason: 'change_held' })]
      work.status = status({ change: { state: 'blocked', reason: 'check_command_missing' } })
    }, '/github?ticket=t7')
    const detail = await screen.findByRole('region', { name: 'Details of #7' })
    const { title, fix } = changeHoldText('check_command_missing')
    expect(within(detail).getByText(`${title}. ${fix}`)).toBeVisible()
    expect(detail).toHaveTextContent('It goes on by itself once changes are not held any more.')
    expect(within(detail).getByText('work.change.check_command').tagName).toBe('CODE')
    expect([...detail.querySelectorAll('.wsp-cmd__text')].map((c) => c.textContent)).toEqual([
      'agentos config reload',
      'agentos gateway restart',
    ])
  })

  it('say of a failed answer that a change of its thread goes on by itself', async () => {
    await open((work) => {
      work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'run_failed' })]
      work.status = status({ change: { state: 'blocked', reason: 'cannot_confine' } })
    }, '/github?ticket=t7')
    const detail = await screen.findByRole('region', { name: 'Details of #7' })
    expect(detail).toHaveTextContent('If a change was asked for in this thread too')
  })

  it.each(['run_failed', 'timed_out', 'interrupted'])(
    'do not say so when the run of the change itself ended with %s',
    async (stageReason) => {
      const change = { attempt: 2, state: 'failed' as const }
      await open((work) => {
        work.tickets = [ticket(7, { stage: 'needs_you', stageReason, attempt: 2, change })]
        work.status = status({ change: { state: 'blocked', reason: 'cannot_confine' } })
      }, '/github?ticket=t7')
      const detail = await screen.findByRole('region', { name: 'Details of #7' })
      expect(detail).toHaveTextContent('A new mention by an allowed person')
      expect(detail).not.toHaveTextContent('If a change was asked for in this thread too')
    },
  )

  it('open by address, with every comment, its decision and the reason', async () => {
    await open((work) => {
      work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'reply_thread_locked' })]
      work.events = [
        event(1),
        event(2, { decision: 'joined', reason: 'context', excerpt: 'First line\nand a second' }),
        event(3, { ticketId: 't9', excerpt: 'Another thread' }),
      ]
    }, '/github?ticket=t7')
    const detail = await screen.findByRole('region', { name: 'Details of #7' })
    await waitFor(() => expect(within(detail).getAllByRole('listitem')).toHaveLength(2))
    const [newest, oldest] = within(detail).getAllByRole('listitem')
    expect(newest).toHaveTextContent('Joined')
    expect(newest).toHaveTextContent('context for the next run')
    expect([...newest!.querySelectorAll('.gr-row')].map((line) => line.textContent)).toEqual([
      'First line\n',
      'and a second',
    ])
    expect(oldest).toHaveTextContent('An allowed person mentioned the agent.')
    expect(detail).toHaveTextContent('Unlock the thread on GitHub first')
    expect(detail).toHaveTextContent('do not go on working in it')
    expect(detail).not.toHaveTextContent('Another thread')
  })

  it('open and close from the keyboard, which stays on the row', async () => {
    const user = userEvent.setup()
    await open((work) => void (work.tickets = [ticket(7)]))
    act(() => row(7)!.focus())
    await user.keyboard('{Enter}')
    expect(row(7)).toHaveAttribute('aria-expanded', 'true')
    expect(at.path).toBe('/github?ticket=t7')
    await user.keyboard('{Enter}')
    expect(screen.queryByRole('region', { name: 'Details of #7' })).toBeNull()
    expect(row(7)).toHaveFocus()
  })

  it('link to the thread and the reply on GitHub, and to the session in the app', async () => {
    await open((work) => void (work.tickets = [ticket(7)]))
    const item = within(row(7)!.closest('li')!)
    expect(item.getByRole('link', { name: 'Thread #7 on GitHub' })).toHaveAttribute(
      'href',
      'https://github.com/acme/site/issues/7',
    )
    expect(item.getByRole('link', { name: 'Reply in #7 on GitHub' })).toHaveAttribute(
      'rel',
      'noopener noreferrer',
    )
    await userEvent.click(item.getByRole('link', { name: 'Latest run for #7, its session' }))
    expect(at.path).toBe(
      `/sessions/${encodeURIComponent('agent:helper:github:channel:acme-site-7')}`,
    )
  })

  it('say when the opened one is in no list shown, once every list answered', async () => {
    await open(undefined, '/github?ticket=t99')
    expect(await screen.findByText(/The opened ticket is not in the lists shown/)).toBeVisible()
  })

  it('do not say so, nor that there are none, while those that need you cannot be read', async () => {
    await open((work) => {
      const real = work.rpc.handlers.get('work.tickets')!
      work.rpc.handle('work.tickets', (params: Record<string, unknown>) => {
        if (params.stage === 'needs_you') throw coded('INTERNAL', 'the database is locked')
        return real(params)
      })
    }, '/github?ticket=t99')
    expect(await screen.findByText(/Could not check what needs you/)).toBeVisible()
    expect(within(area('tickets')!).getByText('No other tickets.')).toBeVisible()
    expect(screen.queryByText('No tickets yet')).toBeNull()
    expect(screen.queryByText(/is not in the lists shown/)).toBeNull()
  })

  it('are said to be none only once those that need you were read', async () => {
    let release = () => {}
    const gate = new Promise<void>((done) => (release = done))
    await open((work) => {
      const real = work.rpc.handlers.get('work.tickets')!
      work.rpc.handle('work.tickets', async (params: Record<string, unknown>) => {
        if (params.stage === 'needs_you') await gate
        return real(params)
      })
    })
    await screen.findByText('No comment has been decided yet.')
    expect(await within(area('tickets')!).findByText('Loading tickets…')).toBeInTheDocument()
    expect(screen.queryByText('No tickets yet')).toBeNull()
    release()
    expect(await screen.findByText('No tickets yet')).toBeVisible()
  })

  it('load older ones on request', async () => {
    await open((work) => void (work.tickets = Array.from({ length: 25 }, (_, i) => ticket(i + 1))))
    await waitFor(() => expect(listed()).toHaveLength(20))
    await userEvent.click(screen.getByRole('button', { name: 'Show older: Answered' }))
    await waitFor(() => expect(listed()).toHaveLength(25))
  })

  it('are said the same with a table for changes that this release cannot make', async () => {
    vi.useFakeTimers({ toFake: ['Date'] }) // the page says how long ago things were
    const said: string[] = []
    for (const change of [
      { state: 'off', reason: 'disabled' },
      { state: 'blocked', reason: 'not_available' },
    ] as const) {
      const { view } = await open((work) => {
        work.status = status({ change })
        work.tickets = [
          ticket(7, { stage: 'needs_you', stageReason: 'run_failed' }),
          ticket(8, { stage: 'replying', stageReason: 'unreachable' }),
          ticket(9, { stage: 'queued' }),
          ticket(10),
        ]
        work.events = [event(1)]
      }, '/github?ticket=t7')
      const detail = await screen.findByRole('region', { name: 'Details of #7' })
      await waitFor(() => expect(listed()).toHaveLength(4))
      await waitFor(() => expect(detail).toHaveTextContent('An allowed person mentioned'))
      said.push(document.querySelector('.ghv')!.textContent!)
      view.unmount()
    }
    expect(said[0]).toContain('The run failed')
    expect(said[1]).toBe(said[0])
  })

  it('say nothing about changes of the code, and link to none', async () => {
    await open((work) => {
      work.status = status({ change: { state: 'blocked', reason: 'not_available' } })
      work.tickets = [ticket(7, { change: { attempt: 1, state: 'ready' } }), ticket(8)]
    }, '/github?ticket=t7')
    await screen.findByRole('region', { name: 'Details of #7' })
    expect(screen.queryByRole('link', { name: /change/i })).toBeNull()
    expect(document.querySelector('a[href*="review"]')).toBeNull()
    expect(document.querySelector('.ghv')).not.toHaveTextContent(
      /review change|cannot change code/i,
    )
  })
})

describe('a ticket with an approved change', () => {
  const approved = {
    stage: 'replying',
    change: { attempt: 1, state: 'approved' },
    replyUrl: null,
  } as const
  const item = (number: number) => row(number)!.closest('li')!
  const why = (number: number) => item(number).querySelector('.ghv-why')?.textContent ?? null

  it.each([
    ['nothing went wrong yet', null, null, null, null],
    [
      'the push fails',
      'push_failed',
      'The commit could not be pushed to GitHub',
      'that the agent’s account may push to its fork',
      null,
    ],
    [
      'an error nobody expected',
      'publish_error',
      'The gateway ran into an error of its own',
      'under turn_outbox.delivery_failed',
      null,
    ],
    [
      'the login is another one',
      'account_mismatch',
      'gh is signed in as a different account than the config names',
      'Sign the agent’s account in',
      'work.github.account_id',
    ],
  ])(
    'speaks of the change and not of an answer until it is published: %s',
    async (_name, stageReason, trouble, fix, setting) => {
      const { work } = await open((it) => {
        it.status = status({ change: { state: 'ready', reason: null } })
        it.tickets = [ticket(7, { ...approved, stageReason })]
      }, '/github?ticket=t7')
      const detail = await screen.findByRole('region', { name: 'Details of #7' })
      expect(why(7)).toBe(
        trouble && `Publishing the change. The last try failed: ${trouble}. It is tried again.`,
      )
      expect(item(7)).toHaveTextContent('Publishing the change')
      expect(detail).toHaveTextContent('for up to 7 days after your approval')
      if (fix) expect(detail).toHaveTextContent(fix)
      if (setting) expect(within(detail).getByText(setting).tagName).toBe('CODE')
      else expect(detail.querySelector('.ghv-setting')).toBeNull()
      expect(item(7)).not.toHaveTextContent(/answer is saved|the reply/i)
      // Published, it owes the reply like any other.
      move(work.tickets[0]!, 'replying', { change: { attempt: 1, state: 'published' } })
      act(() => work.change('tickets'))
      await waitFor(() => expect(item(7)).toHaveTextContent('Posting the reply'))
      expect(item(7)).not.toHaveTextContent('Publishing the change')
    },
  )

  it.each([null, 'unreachable', 'not_signed_in (HTTP 401)'])(
    'says that it waits while changes are held, and why, not what the last try met: %s',
    async (stageReason) => {
      await open((work) => {
        work.status = status({ change: { state: 'off', reason: 'disabled' } })
        work.tickets = [ticket(7, { ...approved, stageReason })]
      }, '/github?ticket=t7')
      const detail = await screen.findByRole('region', { name: 'Details of #7' })
      expect(why(7)).toBeNull()
      expect(item(7)).toHaveTextContent('The approved change waits')
      expect(item(7)).not.toHaveTextContent(/Publishing the change|tried|gh auth login|the network/)
      expect(detail).toHaveTextContent('Changing code on request is turned off. Set it to true.')
      expect(detail).toHaveTextContent('more than 7 days from your approval, you decide again')
      const settings = [...detail.querySelectorAll('.ghv-setting p code')]
      expect(settings.map((code) => code.textContent)).toEqual(['work.change.enabled'])
    },
  )

  it('says so too while all of GitHub work is held, and why only once', async () => {
    const all = { state: 'blocked', reason: 'tools_reduced' } as const
    await open((work) => {
      work.status = status({ ...all, nextPollAt: null, change: all })
      work.tickets = [ticket(7, { ...approved, stageReason: 'not_signed_in' })]
    }, '/github?ticket=t7')
    const detail = await screen.findByRole('region', { name: 'Details of #7' })
    expect(item(7)).toHaveTextContent('The approved change waits')
    expect(item(7)).not.toHaveTextContent(/Publishing the change|is tried/)
    expect(detail.querySelector('.ghv-setting')).toBeNull()
  })

  it('says that it waits while the config names another repository', async () => {
    await open((work) => {
      const other = { ...approved, repo: 'acme/old' }
      // The second had no turn since the config was changed.
      work.tickets = [ticket(7, { ...other, stageReason: 'repository_changed' }), ticket(8, other)]
    }, '/github?ticket=t7')
    const detail = await screen.findByRole('region', { name: 'Details of acme/old#7' })
    expect(why(7)).toBe('The approved change waits. The config names another repository now.')
    expect(why(8)).toBe(why(7))
    expect(detail).toHaveTextContent('published once this setting names its repository again')
    expect(within(detail).getByText('work.github.repo').tagName).toBe('CODE')
    expect(item(7)).not.toHaveTextContent(/saved|posted/)
  })

  // Written out, not taken from the table: one that is missing there would be missing here.
  it.each([
    'publish_branch_moved',
    'publish_pull_closed',
    'publish_fork_refused',
    'publish_login_unusable',
    'publish_refused',
    'publish_workflow_refused',
    'publish_not_done',
    'publish_not_as_approved',
    'change_public_unknown',
  ])('says why it was refused and what helps: %s', async (stageReason) => {
    const said = ticketWhy(stageReason)
    await open((work) => {
      const change = { attempt: 1, state: 'ready' } as const
      work.tickets = [ticket(7, { stage: 'needs_you', stageReason, change, replyUrl: null })]
    })
    await waitFor(() => expect(area('needs')).toContainElement(row(7)))
    expect(why(7)).toBe(`${said.why}.${said.todo ? ` ${said.todo}` : ''}`)
    expect(why(7)).not.toMatch(/does not know|webGithub/)
    act(() => row(7)!.click())
    const detail = await screen.findByRole('region', { name: 'Details of #7' })
    expect(within(detail).getByText(said.next)).toBeVisible()
  })
})

describe('text nobody here wrote', () => {
  const html = '<img src=x onerror="window.pwned=1"><b>bold</b>'

  it('stays text, leads nowhere but GitHub, and gets a mark where it hides something', async () => {
    const comment: Partial<WorkEvent> = {
      actorLogin: `eve${HIDDEN}`,
      excerpt: `${html}\n[link](javascript:1) ${HIDDEN}txt`,
      url: 'https://evil.example/',
      repoThread: 'acme/site#7',
    }
    await open((work) => {
      work.status = status({ accountLogin: `bot${HIDDEN}` })
      work.tickets = [
        ticket(7, {
          title: `${html} safe${HIDDEN}gnp.exe\nsecond`,
          url: 'javascript:window.pwned=1',
          replyUrl: 'https://github.com.evil.example/acme',
          openedBy: `mal${HIDDEN}lory`,
          sessionKey: null,
        }),
      ]
      work.events = [event(1, comment)]
    }, '/github?ticket=t7')
    await waitFor(() => expect(document.querySelectorAll('.ghv-excerpt')).toHaveLength(2))
    const page = document.querySelector('.ghv')!
    expect(page.querySelectorAll('img, b, script')).toHaveLength(0)
    expect(row(7)).toHaveTextContent('<img src=x')
    const marks = (el: Element) => [...el.querySelectorAll('.gr-mark')].map((m) => m.textContent)
    // A line break has no place in a title either.
    expect(marks(row(7)!)).toEqual(['U+202E', 'LF'])
    expect(marks(row(7)!.closest('li')!.querySelector('.ghv-meta')!)).toEqual(['U+202E'])
    expect(marks(source()!)).toEqual(['U+202E'])
    for (const excerpt of document.querySelectorAll('.ghv-decision'))
      expect(marks(excerpt)).toEqual(['U+202E', 'U+202E'])
    expect(page.textContent).not.toContain(HIDDEN)
    expect([...page.querySelectorAll('a')].map((a) => a.getAttribute('href'))).toEqual([
      'https://github.com/acme/site',
    ])
  })
})

describe('a hold of changes that only the owner can end', () => {
  /** The holds that ask nothing of the owner (`lib/github/hold.ts`). */
  const QUIET = ['disabled', 'not_available', 'repository_changed']
  const queued = (number: number, extra: Partial<WorkTicket> = {}) =>
    ticket(number, { stage: 'queued', stageReason: 'change_held', ...extra })
  const approved = (number: number) =>
    ticket(number, { stage: 'replying', change: { attempt: 1, state: 'approved' } })
  const holds = (reason: string, extra = {}) =>
    status({ change: { state: reason === 'disabled' ? 'off' : 'blocked', reason }, ...extra })
  async function show(
    now: WorkStatusResult,
    tickets: WorkTicket[],
    path = '/github',
    fails = false,
  ) {
    const { work } = await open((work) => {
      Object.assign(work, { status: now, tickets, fails })
      const list = work.rpc.handlers.get('work.tickets')!
      work.rpc.handle('work.tickets', (params: Record<string, unknown>) => {
        // The page's own list of them is shorter.
        const busy = (work as FakeWork & { fails: boolean }).fails
        if (busy && params.stage === 'queued' && params.limit === 100) {
          throw coded('UNAVAILABLE', 'busy')
        }
        return list(params)
      })
    }, path)
    return work as FakeWork & { fails: boolean }
  }
  const notice = () => document.querySelector<HTMLElement>('[data-hold]')

  it.each(Object.keys(CHANGE_HOLD_WORDS))('%s: what the page says of it', async (reason) => {
    await show(holds(reason), [queued(7)])
    const { title, fix, setting } = changeHoldText(reason)
    await waitFor(() => expect(row(7)).toBeTruthy())
    const why = row(7)!.closest('li')!.querySelector('.ghv-why')!
    expect(why).toHaveTextContent(`Waiting for a run. Held: ${title}.`)
    if (QUIET.includes(reason)) {
      expect(await screen.findByText('Nothing needs you')).toBeVisible()
      expect(notice()).toBeNull()
      return
    }
    await waitFor(() => expect(notice()).toBeTruthy())
    expect(area('needs')).toContainElement(notice())
    expect(within(notice()!).getByRole('heading', { name: title })).toBeVisible()
    expect(notice()).toHaveTextContent('1 requested change waits for your setup')
    expect(within(notice()!).getByText(fix)).toBeVisible()
    if (setting) expect(within(notice()!).getByText(setting).tagName).toBe('CODE')
    expect(screen.queryByText(/Nothing needs you|No ticket needs you/)).toBeNull()
    expect(screen.getByText('1 needs you')).toBeVisible()
  })

  it('is said once, above the tickets that need the owner', async () => {
    const failed = ticket(5, { stage: 'needs_you', stageReason: 'run_failed' })
    await show(holds('cannot_confine'), [failed, queued(7), queued(8), approved(9)])
    await waitFor(() => expect(notice()).toBeTruthy())
    expect(document.querySelectorAll('[data-hold]')).toHaveLength(1)
    expect(notice()).toHaveTextContent('3 requested changes wait for your setup')
    expect(within(area('needs')!).getAllByRole('listitem')).toHaveLength(1)
    expect(screen.getByText('2 need you')).toBeVisible()
    const waiting = row(9)!.closest('li')!
    expect(waiting).toHaveTextContent('The approved change waits. Held: This machine cannot')
    expect(waiting.textContent!.match(/The approved change waits/g)).toHaveLength(1)
  })

  it('is said also where the filter leaves those tickets out', async () => {
    await show(holds('git_not_found'), [queued(7), ticket(1)], '/github?show=answered')
    await waitFor(() => expect(notice()).toBeTruthy())
    expect(listed()).toEqual(['t1'])
    expect(screen.queryByText('Nothing needs you')).toBeNull()
  })

  it.each([
    ['nothing waits for it', holds('git_not_found'), {}],
    ['the ticket is of another repository', holds('git_not_found'), { repo: 'acme/old' }],
  ])('is not said while %s', async (_name, now, extra) => {
    const other = 'repo' in extra ? queued(7, extra) : ticket(7, { stage: 'queued' })
    await show(now, [other])
    expect(await screen.findByText('Nothing needs you')).toBeVisible()
    expect(notice()).toBeNull()
  })

  it('is not said beside a hold of all GitHub work, which the page has already', async () => {
    const all = { state: 'held', reason: 'safe_mode', nextPollAt: null } as const
    await show(holds('check_command_missing', all), [queued(7)])
    expect(await screen.findByText('No ticket needs you')).toBeVisible()
    expect(notice()).toBeNull()
    expect(source()).toHaveTextContent('The gateway is in safe mode')
  })

  it('keeps "Nothing needs you" back while what waits cannot be read', async () => {
    const work = await show(holds('git_not_found'), [queued(7)], '/github', true)
    expect(await screen.findByText(/^Could not check what needs you/)).toBeVisible()
    expect(row(7)).toBeTruthy()
    expect(screen.queryByText(/Nothing needs you|No ticket needs you/)).toBeNull()
    work.fails = false
    await userEvent.setup().click(within(area('needs')!).getByRole('button'))
    await waitFor(() => expect(notice()).toBeTruthy())
  })

  it('goes once the gateway says that changes are not held any more', async () => {
    const work = await show(holds('git_not_found'), [queued(7)])
    await waitFor(() => expect(notice()).toBeTruthy())
    work.status = status({ change: { state: 'ready', reason: null } })
    act(() => work.change('source'))
    expect(await screen.findByText('Nothing needs you')).toBeVisible()
    expect(notice()).toBeNull()
  })
})

describe('decisions', () => {
  it('give each comment its outcome and a reason, and mark what did not run', async () => {
    await open((work) => {
      work.events = [
        event(1),
        event(2, { decision: 'refused', reason: 'sender_not_allowed', actorLogin: 'mallory' }),
        event(3, {
          decision: 'would_accept',
          reason: 'allowed_person_without_mention',
          repoThread: 'acme/site#8',
          ticketId: null,
        }),
        event(4, { reason: 'owner_note', actorLogin: '', url: '' }),
      ]
    })
    const list = await waitFor(() => {
      const items = within(area('decisions')!).getAllByRole('listitem')
      expect(items).toHaveLength(4)
      return items
    })
    expect(list[0]).toHaveTextContent('You #7')
    expect(list[1]).toHaveTextContent('alice #8')
    expect(list[1]).toHaveTextContent('Would accept')
    expect(list[1]).toHaveTextContent('not run')
    expect(list[2]).toHaveTextContent('mallory #7')
    expect(list[2]).toHaveTextContent('Refused. The author is not on the list')
    // Nothing more to say about an ordinary mention; an opened ticket still says it.
    expect(list[3]!.querySelector('.ghv-decision__reason')).toHaveTextContent(/^Accepted\.$/)
  })
})

describe('a gateway that cannot be asked', () => {
  it('keeps the rest when one read fails, and tries that one again', async () => {
    const { work } = await open((it) => {
      it.tickets = [ticket(7)]
      it.rpc.handle('work.events', () => {
        throw coded('INTERNAL', 'the database is locked')
      })
    })
    const failed = await within(area('decisions')!).findByRole('alert')
    expect(failed).toHaveTextContent('Could not load the decisions. the database is locked')
    expect(listed()).toEqual(['t7'])
    work.rpc.handle('work.events', { events: [], nextCursor: null })
    await userEvent.click(within(failed).getByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('No comment has been decided yet.')).toBeVisible()
  })

  it.each([
    ['UNAVAILABLE', null, 'GitHub work did not start in this gateway'],
    ['work.operator_required', { via: 'process' }, 'This connection is an agent’s'],
  ])('says once why nothing can be read: %s', async (code, details, words) => {
    const { rpc, show } = mount()
    rpc.handle('work.status', () => {
      throw Object.assign(coded(code, 'raw'), { details })
    })
    show()
    expect(await screen.findByRole('alert')).toHaveTextContent(words)
    expect(area('tickets')).toBeNull()
    rpc.handle('work.status', () => status())
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(area('tickets')).toBeTruthy())
  })

  it('offers to reconnect when an agent command was running as the app connected', async () => {
    standing('window')
    const { rpc, show } = mount()
    rpc.handle('work.status', () => {
      throw Object.assign(coded('work.operator_required', 'raw'), { details: { via: 'window' } })
    })
    show()
    expect(await screen.findByText(/An agent command was running/)).toBeVisible()
    expect(screen.queryByRole('alert')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Reconnect' }))
    expect(rpc.reconnects).toEqual([{ force: true }])

    // The command has ended: this connection is taken for the owner's.
    connection(rpc, 'disconnected')
    const waiting = screen.getByRole('button', { name: 'Reconnecting…' })
    expect(waiting).toHaveAttribute('aria-disabled')
    // One attempt is on its way: another press would start over.
    await userEvent.click(waiting)
    expect(rpc.reconnects).toHaveLength(1)
    rpc.handle('work.status', () => status())
    connection(rpc, 'connected')
    act(() => {
      standing(null)
      rpc.emit('_hello', {})
    })
    expect(await screen.findByRole('heading', { name: 'Tickets' })).toBeVisible()
    // The button is gone with its page: the keyboard goes on at the top of the new one.
    expect(screen.getByRole('heading', { name: 'GitHub', level: 1 })).toHaveFocus()
  })

  it('says so also when only the refusal names the command', async () => {
    useOperatorStanding.setState({ known: false, proved: false, via: null })
    const { rpc, show } = mount()
    rpc.handle('work.status', () => {
      throw Object.assign(coded('work.operator_required', 'raw'), { details: { via: 'window' } })
    })
    show()
    expect(await screen.findByRole('button', { name: 'Reconnect' })).toBeVisible()
  })

  it('takes the keyboard along when that takes the place of an open dialog', async () => {
    await open(
      (work) => void (work.tickets = [ticket(7, { stage: 'running' })]),
      '/github?ticket=t7',
    )
    await userEvent.click(await screen.findByRole('button', { name: 'Stop ticket #7' }))
    act(() => standing('window'))
    expect(screen.queryByRole('alertdialog')).toBeNull()
    expect(screen.getByRole('button', { name: 'Reconnect' })).toHaveFocus()
  })

  it('takes no keyboard that was not in the page', async () => {
    const { rpc } = await open()
    const outside = document.createElement('button')
    document.body.append(outside)
    act(() => outside.focus())
    act(() => outside.blur())
    act(() => standing('window'))
    expect(screen.getByRole('button', { name: 'Reconnect' })).toBeVisible()
    expect(document.body).toHaveFocus()
    expect(rpc.reconnects).toEqual([])
    outside.remove()
  })

  it.each([
    ['not_paired', 'This Mac is waiting to be paired', 'Pair this Mac to use it.'],
    ['not_confirmed', 'Touch ID was not confirmed', 'This Mac is paired with the gateway'],
    ['rejected', 'The gateway does not accept this Mac', 'no longer accepts this Mac’s key'],
    ['host_mismatch', 'The gateway does not accept this Mac', 'at another address'],
  ] as const)('says why the gateway holds the connection: %s', (hold, title, words) => {
    useDeviceAccess.setState({ required: true, enroll: true, hold })
    const { show } = mount()
    show()
    expect(screen.getByText(title)).toBeVisible()
    expect(document.querySelector('.ghv-whole')).toHaveTextContent(words)
  })

  it('does not tell to update a gateway it is just connecting to again', () => {
    // After pairing: the client still has the short list of a connection that was held.
    const { rpc, show } = mount()
    rpc.methods = ['devices.enroll.complete']
    connection(rpc, 'disconnected')
    show()
    expect(screen.queryByText('Not available on this gateway')).toBeNull()
  })

  it('leads to the pairing while the gateway holds the connection', async () => {
    useDeviceAccess.setState({ required: true, enroll: true, hold: 'not_paired' })
    const { rpc, show } = mount()
    show()
    expect(screen.getByText('This Mac is waiting to be paired')).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: 'Open Settings › Gateway' }))
    expect(useUi.getState()).toMatchObject({ settingsOpen: true, settingsSection: 'gateway' })
    // Every read would be refused as well.
    expect(rpc.asked).toEqual([])
  })

  it.each([
    ['one without GitHub work', ['sessions.list']],
    ['one that lists no method', null],
  ])('asks nothing of an older gateway: %s', async (_name, methods) => {
    const { rpc, show } = mount()
    rpc.methods = methods
    show()
    if (methods) expect(screen.getByText('Not available on this gateway')).toBeVisible()
    await act(async () => {})
    expect(document.querySelector('.ghv')).toBeNull()
    expect(rpc.asked).toEqual([])
  })

  it.each([
    ['stopped', 'Gateway off'],
    ['starting', 'Waiting for the gateway'],
    ['error', 'Gateway failed'],
  ] as const)('says where a gateway that is %s stands', (state, words) => {
    gatewayStatus({ state, url: null })
    const { rpc, show } = mount()
    show()
    expect(screen.getByText(words)).toBeVisible()
    expect(rpc.asked).toEqual([])
  })
})

describe('a lost connection', () => {
  beforeEach(() => void vi.useFakeTimers({ shouldAdvanceTime: true }))
  const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)))

  it('keeps what was read, says how old it is, and turns Stop off with the reason', async () => {
    const { rpc } = await open((work) => {
      work.tickets = [ticket(7, { stage: 'running' })]
    }, '/github?ticket=t7')
    await screen.findByRole('button', { name: 'Stop ticket #7' })
    connection(rpc, 'disconnected')
    // A short drop is not worth a word.
    await pass(1_000)
    expect(screen.queryByText('Not connected')).toBeNull()
    await pass(3_000)
    expect(screen.getByText('Not connected')).toBeVisible()
    expect(listed()).toEqual(['t7'])
    expect(source()).toHaveTextContent('Last known: acme/site')
    expect(area('needs')).toHaveTextContent('No ticket needed you when the connection was lost')
    const stop = screen.getByRole('button', { name: 'Stop ticket #7' })
    expect(stop).toHaveAttribute('aria-disabled', 'true')
    expect(stop).toHaveAccessibleDescription(/not connected to the gateway/)
    act(() => stop.click())
    expect(screen.queryByRole('alertdialog')).toBeNull()

    connection(rpc, 'connected')
    act(() => rpc.emit('_hello', {}))
    await pass(100)
    expect(screen.queryByText('Not connected')).toBeNull()
    expect(screen.getByRole('button', { name: 'Stop ticket #7' })).not.toHaveAttribute(
      'aria-disabled',
    )
  })

  it('has a page of its own when nothing was read yet', async () => {
    const rpc = new GatewayRpc()
    rpc.state = 'disconnected'
    const { show } = mount('/github', rpc)
    show()
    await pass(4_000)
    expect(screen.getByText('Not connected to the gateway')).toBeVisible()
    expect(rpc.asked).toEqual([])
  })
})

describe('the keyboard', () => {
  beforeEach(() => void vi.useFakeTimers({ shouldAdvanceTime: true }))
  const settle = () => act(async () => void (await vi.advanceTimersByTimeAsync(400)))

  it('stays on a ticket that moves to another list', async () => {
    const { work } = await open((it) => {
      it.tickets = [ticket(7, { stage: 'running' }), ticket(8)]
    })
    act(() => row(7)!.focus())
    move(work.tickets[0]!, 'needs_you', { stageReason: 'run_failed' })
    act(() => work.change('tickets'))
    await settle()
    expect(area('needs')).toContainElement(row(7))
    expect(row(7)).toHaveFocus()
  })

  it('goes to the heading of the lists when its ticket left them', async () => {
    const { work } = await open(
      (it) => void (it.tickets = [ticket(7, { stage: 'running' })]),
      '/github?show=working',
    )
    act(() => row(7)!.focus())
    move(work.tickets[0]!, 'answered')
    act(() => work.change('tickets'))
    await settle()
    expect(row(7)).toBeNull()
    expect(screen.getByRole('heading', { name: 'Tickets' })).toHaveFocus()
  })

  it('comes back from a dialog over the page when its ticket moved meanwhile', async () => {
    const { work } = await open((it) => {
      it.tickets = [ticket(7, { stage: 'running' }), ticket(8)]
    })
    act(() => row(7)!.focus())
    const dialog = document.createElement('div')
    dialog.setAttribute('role', 'dialog')
    const field = document.createElement('input')
    dialog.append(field)
    document.body.append(dialog)
    act(() => field.focus())
    await settle()
    move(work.tickets[0]!, 'needs_you', { stageReason: 'run_failed' })
    act(() => work.change('tickets'))
    await settle()
    expect(field).toHaveFocus()
    act(() => dialog.remove())
    // Sooner than the next tick of the page's clock.
    await act(async () => void (await vi.advanceTimersByTimeAsync(50)))
    expect(area('needs')).toContainElement(row(7))
    expect(row(7)).toHaveFocus()
  })

  it('is not taken back from outside the page', async () => {
    const { work } = await open((it) => void (it.tickets = [ticket(7)]))
    const outside = document.createElement('button')
    document.body.append(outside)
    act(() => row(7)!.focus())
    act(() => outside.focus())
    await settle()
    act(() => outside.blur())
    act(() => work.change('tickets'))
    await settle()
    expect(document.body).toHaveFocus()
    outside.remove()
  })

  it('goes through the page in reading order', async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    await open((work) => {
      work.tickets = [ticket(7, { stage: 'needs_you', stageReason: 'run_failed' }), ticket(8)]
      work.events = [event(1)]
    }, '/github?ticket=t7')
    await screen.findByRole('button', { name: 'Stop ticket #7' })
    const seen: string[] = []
    for (;;) {
      await user.tab()
      const now = document.activeElement!
      if (!now.closest('.ghv')) break
      seen.push(now.getAttribute('aria-label') ?? now.textContent!)
    }
    expect(seen).toEqual([
      'acme/site',
      '#7 Question 7',
      'Thread #7 on GitHub',
      'Reply in #7 on GitHub',
      'Latest run for #7, its session',
      'alice: open the comment on GitHub',
      'Stop ticket #7',
      'All others',
      '#8 Question 8',
      'Thread #8 on GitHub',
      'Reply in #8 on GitHub',
      'Latest run for #8, its session',
      'alice #7: open the comment on GitHub',
    ])
  })
})
