import { renderToStaticMarkup } from 'react-dom/server'
import { createElement } from 'react'
import { describe, expect, it } from 'vitest'
import { change, checks, PATCH, refused } from '@/test/github-change'
import { status } from '@/test/github-work'
import { hasMarks, Shown, spelled } from './marks'
import { parsePatch } from './patch'
import {
  checkWarning,
  commandLine,
  complete,
  discardText,
  duration,
  failedNext,
  failedWhy,
  FILE_LETTERS,
  fileStatusText,
  follows,
  holdOf,
  movedOn,
  noLinesText,
  noPullText,
  offersOf,
  planText,
  publicNow,
  publicTexts,
  refusalOf,
  sameVersion,
  show,
  startsOpen,
} from './review-logic'
import { NOT_CONNECTED } from '@/lib/ws-rpc'
import { changeHoldText, TICKET_WORDS, ticketWhy } from './words'

const kinds = (text: string) =>
  parsePatch(text).map(({ kind, text, old, new: now }) => [kind, text, old, now])

describe('the lines of a file', () => {
  it('have their numbers before and after, and leave out only what the page says itself', () => {
    expect(kinds(PATCH)).toEqual([
      ['part', '@@ -1,3 +1,3 @@', null, null],
      ['same', '# Site', 1, 1],
      ['del', 'The port is 80.', 2, null],
      ['add', 'The port is 8080.', null, 2],
      ['same', 'Have fun.', 3, 3],
    ])
  })

  it('stay lines when they look like something git says', () => {
    const text = [
      'diff --git a/x b/x',
      '--- a/x',
      '+++ b/x',
      '@@ -1,3 +1,4 @@ def f():',
      '--- a/x',
      '-diff --git a/x b/x',
      '+++ b/x',
      '+@@ -9,9 +9,9 @@',
      '+index 1..2',
      ' @@ -1 +1 @@',
      '',
    ].join('\n')
    expect(kinds(text)).toEqual([
      ['part', '@@ -1,3 +1,4 @@ def f():', null, null],
      ['del', '-- a/x', 1, null],
      ['del', 'diff --git a/x b/x', 2, null],
      ['add', '++ b/x', null, 1],
      ['add', '@@ -9,9 +9,9 @@', null, 2],
      ['add', 'index 1..2', null, 3],
      ['same', '@@ -1 +1 @@', 3, 4],
    ])
  })

  it('are split at a line feed alone', () => {
    const text = '@@ -0,0 +1,2 @@\n+safe\r evil()\u2028\u0085more\n+next\r\n'
    expect(kinds(text).slice(1)).toEqual([
      ['add', 'safe\r evil()\u2028\u0085more', null, 1],
      ['add', 'next\r', null, 2],
    ])
  })

  it('show what git says about the file: its mode, its old name, no line at the end', () => {
    const text = [
      'diff --git a/run.sh b/start.sh',
      'old mode 100644',
      'new mode 100755',
      'similarity index 90%',
      'rename from run.sh',
      'rename to start.sh',
      'index 1..2',
      '--- a/run.sh',
      '+++ b/start.sh',
      '@@ -1 +1 @@',
      '-a',
      '\\ No newline at end of file',
      '+b',
      '\\ No newline at end of file',
    ].join('\n')
    expect(parsePatch(text).filter((line) => line.kind === 'about')).toHaveLength(7)
    expect(parsePatch('diff --git a/x b/x\nold mode 100644\nnew mode 100755\n')).toHaveLength(2)
    expect(parsePatch('')).toEqual([])
  })

  it('are one where a part names no count, on either side', () => {
    // A file of one line that is deleted, and one that is added.
    expect(kinds('@@ -1 +0,0 @@\n-gone\n')).toEqual([
      ['part', '@@ -1 +0,0 @@', null, null],
      ['del', 'gone', 1, null],
    ])
    expect(kinds('@@ -0,0 +1 @@\n+new\n')).toEqual([
      ['part', '@@ -0,0 +1 @@', null, null],
      ['add', 'new', null, 1],
    ])
  })

  it('are as many as the gateway counted, or something is missing', () => {
    const file = change().files[0]!
    expect(complete(file, parsePatch(PATCH))).toBe(true)
    expect(complete({ ...file, added: 2 }, parsePatch(PATCH))).toBe(false)
    expect(complete({ ...file, removed: 0 }, parsePatch(PATCH))).toBe(false)
    expect(complete(file, [])).toBe(false)
    expect(complete({ ...file, added: 0, removed: 0 }, [])).toBe(true)
  })

  it('never leave out a line a part does not account for', () => {
    // git never prints this; if something does, the owner sees it.
    const text = '@@ -1 +1 @@\n-a\n+b\n--- hidden\n+++ hidden too\n'
    expect(kinds(text).slice(3)).toEqual([
      ['about', '--- hidden', null, null],
      ['about', '+++ hidden too', null, null],
    ])
  })
})

describe('characters that would hide something', () => {
  const shown = (text: string, name = false) =>
    renderToStaticMarkup(createElement(Shown, { name, children: text })).replace(/<[^>]*>/g, '')

  it('get a mark each, in the place where they are', () => {
    expect(shown('a\u202eb\u200bc')).toBe('aU+202EbU+200Bc')
    expect(shown('\u001b[31mred\u0007')).toBe('ESC[31mredU+0007')
    expect(shown('pass\rfail\r')).toBe('passCRfailCR')
    expect(shown('x\u{e0041}y')).toBe('xU+E0041y')
    expect(spelled('safe\u202egnp.exe')).toBe('safe[U+202E]gnp.exe')
  })

  it('are one mark when one of them stands there many times in a row', () => {
    const many = '\u0001'.repeat(250_000)
    const html = renderToStaticMarkup(createElement(Shown, { children: `a${many}b` }))
    expect(html).toBe('a<span class="gr-mark">U+0001 ×250000</span>b')
    expect(shown('\u0001\u0001\u0002x\u0002y')).toBe('U+0001 ×2U+0002xU+0002y')
    expect(spelled('a\u200b\u200bb')).toBe('a[U+200B ×2]b')
    expect(shown('a\ufe0f\ufe0f\ufe0fb')).toBe('aU+FE0F ×3b')
  })

  it('leaves text and emoji alone, and a tab and a line break where they belong', () => {
    const text = 'const x = 1\t// \u{1F600} ❤\ufe0f äß日本 עברית\nnext'
    expect(shown(text)).toBe(text)
    expect(hasMarks(text)).toBe(false)
    expect(shown('a\nb\tc', true)).toBe('aLFbTABc')
    expect(spelled('a\nb')).toBe('a[LF]b')
  })

  it('is never markup', () => {
    const html = renderToStaticMarkup(createElement(Shown, { children: '<img src=x>\u202e<b>' }))
    expect(html).toContain('&lt;img src=x&gt;')
    expect(html).not.toContain('<img')
  })
})

describe('the version on the page', () => {
  const read = show(change())

  it('is the same one wherever it stands by now', () => {
    const later = [
      change({ state: 'approved', approvalDigest: null, approvedAt: 1 }),
      change({ state: 'superseded', approvalDigest: null }),
      change({
        state: 'published',
        approvalDigest: null,
        pushedAt: 2,
        pull: { number: 12, url: 'https://github.com/acme/site/pull/12' },
        head: { owner: 'helper-bot', repo: 'helper-bot/site', branch: 'agentos/issue-7-t7' },
      }),
    ]
    for (const now of later) expect(sameVersion(read, now), now.state).toBe(true)
    expect(follows(read, later[0]!)).toBe(true)
  })

  it.each([
    ['another run', change({ attempt: 2 })],
    ['another commit', change({ commit: 'e'.repeat(40) })],
    ['another digest', change({ approvalDigest: 'e'.repeat(64) })],
    ['a digest that does not fit any more', change({ approvalDigest: null })],
    ['another title', change({ title: 'Other' })],
    ['another answer', change({ reply: 'Other' })],
    ['another base', change({ baseBranch: 'release' })],
    ['another commit it starts from', change({ baseSha: 'b'.repeat(40) })],
    ['another commit it goes on top of', change({ parentSha: 'b'.repeat(40) })],
    ['another branch', change({ head: { owner: 'helper-bot', repo: null, branch: 'agentos/x' } })],
    ['another request', change({ note: 'Name the host' })],
    ['another fork', change({ head: { owner: 'mallory', repo: null, branch: 'agentos/x' } })],
    ['another file', change({ files: [] })],
    ['another end of the check', change({ checks: checks({ exitCode: 1, state: 'failed' }) })],
    ['another output', change({ checks: checks({ output: 'other' }) })],
  ])('is not %s', (_name, now) => {
    expect(sameVersion(read, now)).toBe(false)
    expect(follows(read, now)).toBe(false)
  })

  it('is known by its digest, also after a time without one', () => {
    const approved = { state: 'approved', approvalDigest: null, approvedAt: 1 } as const
    const again = (digest: string | null) =>
      change({ stateReason: 'publish_refused', approvedAt: 1, approvalDigest: digest })
    const later = show(change(approved), read)
    expect(follows(later, again(read.digest))).toBe(true)
    expect(follows(later, again('e'.repeat(64)))).toBe(false)
    expect(follows(later, again(null))).toBe(false)
    // One the gateway did not stand for, and now does again.
    expect(follows(show(change({ approvalDigest: null })), change())).toBe(false)
    // Opened while it had none: there is nothing to compare, and nothing was decided on.
    expect(follows(show(change(approved)), again(read.digest))).toBe(true)
  })

  it('has moved on for an open dialog as soon as anything about it is not as it was', () => {
    const about = change()
    expect(movedOn(about, change())).toBe(false)
    expect(movedOn(about, change({ updatedAt: 1, latestAttempt: 1 }))).toBe(false)
    for (const now of [
      null,
      change({ attempt: 2 }),
      change({ commit: 'e'.repeat(40) }),
      change({ approvalDigest: 'e'.repeat(64) }),
      change({ state: 'approved' }),
      change({ approvedAt: 1 }),
      change({ pushedAt: 1 }),
    ]) {
      expect(movedOn(about, now)).toBe(true)
    }
  })

  it('gives way unasked only while there was nothing to read', () => {
    const writing = change({ state: 'writing', commit: null, files: [], approvalDigest: null })
    expect(follows(null, read.change)).toBe(true)
    expect(follows(show(writing), read.change)).toBe(true)
    expect(follows(read, { ...writing, attempt: 2 })).toBe(false)
  })
})

describe('what holds a change', () => {
  it('is the reason the gateway gives, or the other repository', () => {
    const ready = { state: 'ready', reason: null } as const
    const here = change()
    expect(holdOf(here, undefined)).toBeNull()
    expect(holdOf(here, status({ change: ready }))).toBeNull()
    expect(holdOf(here, status({ change: ready, repo: 'Acme/Site' }))).toBeNull()
    expect(holdOf(here, status({ change: ready, repo: 'acme/shop' }))?.setting).toBe(
      'work.github.repo',
    )
    const blocked = (reason: string) => status({ change: { state: 'blocked', reason } })
    expect(holdOf(here, blocked('not_available'))?.title).toBe(
      'The gateway’s release cannot change code yet',
    )
    // What holds all of GitHub work holds changes too.
    expect(holdOf(here, blocked('restart_needed'))?.command).toBe('agentos gateway restart')
    expect(holdOf(here, blocked('moon_phase'))?.detail).toBe('moon_phase')
  })

  it('names the switch that is off, of the two that are called the same', () => {
    const off = { state: 'off', reason: 'disabled' } as const
    expect(holdOf(change(), status({ change: off }))?.setting).toBe('work.change.enabled')
    const all = status({ state: 'off', reason: 'disabled', change: off })
    expect(holdOf(change(), all)?.setting).toBe('work.enabled')
  })
})

describe('the check', () => {
  it('is named in the confirmation unless it passed, and nobody reads "exit null"', () => {
    expect(checkWarning(checks())).toBeNull()
    expect(checkWarning(checks({ state: 'failed', exitCode: 1 }))).toBe(
      'The checks failed (exit 1). You are publishing it anyway.',
    )
    const others = [
      checkWarning(checks({ state: 'failed', exitCode: null })),
      checkWarning(checks({ state: 'timed_out', exitCode: null })),
      checkWarning(checks({ state: 'not_started', exitCode: 127 })),
      checkWarning(null),
    ]
    expect(others[0]).toContain('too much memory or disk')
    expect(others[1]).toContain('stopped at their time limit')
    expect(others[2]).toContain('nothing was checked')
    expect(others[3]).toContain('No check ran')
    for (const said of others) {
      expect(said).toMatch(/You are publishing it anyway\.$/)
      expect(said).not.toMatch(/null|undefined|exit/)
    }
  })

  it('says the command and its time as somebody would', () => {
    expect(commandLine(['make', 'test'])).toBe('make test')
    expect(commandLine(['sh', '-c', 'a b', '', '$(x)'])).toBe('sh -c "a b" "" "$(x)"')
    expect([850, 12_400, 185_000].map(duration)).toEqual(['850 ms', '12 s', '3 min 5 s'])
  })
})

it('closes a file with more than 400 changed lines', () => {
  const [file] = change().files
  expect(startsOpen({ ...file!, added: 200, removed: 200 })).toBe(true)
  expect(startsOpen({ ...file!, added: 201, removed: 200 })).toBe(false)
})

describe('a decision the gateway did not take', () => {
  it('says why, and whether there is anything to try again', () => {
    expect(refusalOf(refused('work.operator_required', { via: 'window' }))).toMatchObject({
      unproved: { via: 'window' },
    })
    const held = refusalOf(refused('work.change_held', { reason: 'disabled' }))
    expect(held.text).toContain('Changing code on request is turned off. Set it to true.')
    expect(held.over).toBeUndefined()
    const other = refusalOf(refused('work.change_terms_changed'))
    expect(other).toMatchObject({ over: true })
    expect(other.text).toContain('is not what you read')
    const late = refusalOf(refused('work.change_not_ready', { state: 'discarded' }))
    expect(late).toMatchObject({ over: true })
    expect(late.text).toContain('It is: Discarded.')
    expect(refusalOf(refused('work.not_found')).over).toBe(true)
    const closed = Object.assign(new Error('Cancelled'), { name: 'SignCancelled' })
    expect(refusalOf(closed).text).toBe('Nothing was signed, so nothing was sent.')
    expect(refusalOf(new Error('Connection closed')).text).toContain('Connection closed')
  })

  it('is sure only where nothing can have run', () => {
    for (const code of ['signature_invalid', 'signature_required', 'revoked']) {
      const { text, unsure } = refusalOf(refused(`device.${code}`))
      expect(unsure, code).toBeUndefined()
      expect(text).toBe(`Nothing was decided. refused: device.${code}`)
    }
    const { text, unsure } = refusalOf(new Error(NOT_CONNECTED))
    expect(unsure).toBeUndefined()
    expect(text).toBe('Nothing was decided, as there was no connection to the gateway.')
    for (const error of [
      new Error('Connection closed'),
      refused('UNAVAILABLE'),
      refused('INTERNAL_ERROR'),
      // The gateway's own words, not those of the client.
      Object.assign(refused('INTERNAL_ERROR'), { message: NOT_CONNECTED }),
    ]) {
      expect(refusalOf(error).unsure, error.message).toBe(true)
      expect(refusalOf(error).text).toContain('did not confirm it')
    }
  })
})

const PULL = { number: 12, url: 'https://github.com/acme/site/pull/12' }

describe('what approving does', () => {
  it('is said for a new pull request and for one that is there', () => {
    const now = { ahead: true, held: false }
    expect(planText(change(), '#7', now)).toEqual({
      title: 'What approving does',
      lead: 'The gateway pushes this commit to a branch in helper-bot’s fork, opens a draft pull request from it, and answers in #7.',
    })
    expect(planText(change({ pull: PULL }), '#7', now).lead).toBe(
      'The gateway pushes this commit to the branch of pull request #12, and answers in #7.',
    )
  })

  it('promises nothing while changes are held, or while that is not known', () => {
    for (const pull of [null, PULL]) {
      const held = planText(change({ pull }), '#7', { ahead: true, held: true })
      expect(held.title).toBe('What approving would do')
      expect(held.lead).toMatch(/^It is off for now\. The gateway would push /)
      const unknown = planText(change({ pull }), '#7', { ahead: true, held: null })
      expect(unknown.lead).toBe('It is not known yet whether changes are held.')
    }
  })

  it('is nothing once there is nothing to approve', () => {
    for (const held of [true, false, null]) {
      expect(planText(change(), '#7', { ahead: false, held })).toEqual({
        title: 'Where it goes',
        lead: null,
      })
    }
  })

  it('shows what hides in the name of the fork', () => {
    const odd = { owner: `helper${String.fromCodePoint(0x202e)}`, repo: null, branch: 'b' }
    const { lead } = planText(change({ head: odd }), '#7', { ahead: true, held: false })
    expect(lead).toContain('helper[U+202E]’s fork')
  })
})

describe('what is public', () => {
  it('is said of the newest version, as the gateway has it now, and of no other', () => {
    const one = change()
    expect(publicNow(one, { current: true, newer: null })).toBe('Nothing of it is public.')
    expect(publicNow(one, { current: false, newer: null })).toBeNull()
    expect(publicNow(one, { current: true, newer: change({ attempt: 2 }) })).toBeNull()
  })

  it('is never nothing after an approval or a push', () => {
    for (const extra of [{ approvedAt: 5 }, { pushedAt: 5 }, { approvedAt: 5, pushedAt: 6 }]) {
      const said = publicNow(change(extra), { current: true, newer: null })
      expect(said).toBeTruthy()
      expect(said).not.toContain('Nothing')
    }
  })

  it('will be every text for GitHub, word for word', () => {
    const { kept, texts } = publicTexts(change(), '#7')
    expect(kept).toBeNull()
    expect(texts.map(({ name, text }) => [name, text])).toEqual([
      ['Title of the pull request', 'Say which port'],
      ['Text of the pull request', 'Requested in #7.\n\nThe README names the port now.'],
      ['Answer in #7', 'The README names the port now.'],
      ['Commit message', 'Say which port\n\nRequested in #7. Written by an AI agent.'],
    ])
    // The one text that does not go out quite as it stands there.
    expect(texts.map(({ hint }) => hint)).toEqual([
      undefined,
      undefined,
      'The gateway puts the link to the pull request in front of it.',
      undefined,
    ])
  })

  it('will not be the title and the text where a pull request is there and keeps its own', () => {
    const { kept, texts } = publicTexts(change({ pull: PULL }), '#7')
    expect(kept).toBe('Pull request #12 keeps the title and text it has.')
    expect(texts.map(({ name }) => name)).toEqual(['Answer in #7', 'Commit message'])
    // Once it is published, that pull request may be the one it opened.
    const after = publicTexts(change({ pull: PULL, state: 'published' }), '#7')
    expect(after.kept).toBeNull()
    expect(after.texts).toHaveLength(4)
  })
})

describe('the decisions that are offered', () => {
  const held = changeHoldText('safe_mode')
  const free = { ready: true, held: null, connected: true }

  it('are three on a version that waits', () => {
    expect(offersOf(change(), free)).toEqual({
      approve: 'on',
      revise: 'on',
      discard: 'on',
      why: null,
    })
  })

  it('have no approval for a version without a digest', () => {
    expect(offersOf(change({ approvalDigest: null }), free)).toEqual({
      approve: 'off',
      revise: 'on',
      discard: 'on',
      why: 'This version cannot be approved.',
    })
  })

  it('are a discard alone while changes are held', () => {
    const said = offersOf(change(), { ...free, held })
    expect(said).toMatchObject({ approve: 'off', revise: 'off', discard: 'on' })
    expect(said.why).toBe(`Held: ${held.title}. Discarding works.`)
  })

  it('are off while the gateway is away, whatever else is so', () => {
    for (const more of [{}, { held }]) {
      const said = offersOf(change(), { ...free, ...more, connected: false })
      expect(said).toMatchObject({ approve: 'off', revise: 'off', discard: 'off' })
      expect(said.why).toBe('The decisions are off until the connection is back.')
    }
  })

  it('are another version alone where nothing waits for a decision', () => {
    const over = change({ state: 'failed', approvalDigest: null })
    const last = { ...free, ready: false }
    expect(offersOf(over, last)).toEqual({ approve: null, revise: 'on', discard: null, why: null })
    // Of a run that left nothing there is nothing to discard.
    expect(offersOf(over, { ...last, held })).toEqual({
      approve: null,
      revise: 'off',
      discard: null,
      why: `Held: ${held.title}.`,
    })
  })
})

describe('words that differ for a change', () => {
  it('do not give the time limit of a question for that of a change', () => {
    expect(failedWhy('timed_out')).toBe('The run took too long and was cancelled')
    expect(failedWhy('timed_out')).not.toBe(ticketWhy('timed_out').why)
    expect(failedWhy('no_change')).toBe(ticketWhy('no_change').why)
  })

  it('ask for a request after any failed run, as a plain mention asks for an answer', () => {
    for (const reason of ['timed_out', 'interrupted', 'run_failed', 'no_answer']) {
      expect(ticketWhy(reason).next).toContain('mention')
      expect(failedNext(reason)).toContain('A new request by an allowed person in the thread')
      expect(failedNext(reason)).not.toMatch(/mention|No reply/)
    }
    for (const reason of ['run_failed', 'no_answer'])
      expect(failedNext(reason)).toMatch(/its session.*under work\.change_failed/)
    // What only a change can end with has a next step of its own.
    const own = Object.keys(TICKET_WORDS).filter((word) => /^(change|publish)_/.test(word))
    for (const reason of own) expect(failedNext(reason)).toBe(ticketWhy(reason).next)
  })

  it('speak of a deletion only where one can come', () => {
    for (const ahead of [true, false]) {
      const never = discardText({ approvedAt: null, pushedAt: null }, { ahead })
      expect(never).toMatch(/lines.* 30 /)
      for (const one of [
        { approvedAt: 1, pushedAt: null },
        { approvedAt: null, pushedAt: 1 },
      ])
        expect(discardText(one, { ahead })).not.toMatch(/lines|days/)
    }
    expect(discardText(change(), { ahead: true })).toMatch(/You cannot undo it\.$/)
  })

  it('tell lines that are gone from lines that did not come this time', () => {
    const gone = noLinesText(refused('UNAVAILABLE', { reason: 'not_kept' }))
    expect(gone).toMatchObject({ gone: true, text: expect.stringContaining('no longer be read') })
    for (const error of [
      refused('UNAVAILABLE'),
      refused('work.operator_required', { reason: 'not_kept' }),
      new Error('lost\u202e'),
    ])
      expect(noLinesText(error)).toMatchObject({
        gone: false,
        text: expect.not.stringContaining('no longer'),
      })
    expect(noLinesText(new Error('lost\u202e')).text).toBe('lost[U+202E]')
  })

  it('promise a draft only while one can still be opened', () => {
    for (const state of ['ready', 'approved'] as const)
      expect(noPullText({ state })).toBe('a new one, as a draft')
    for (const state of ['discarded', 'superseded'] as const)
      expect(noPullText({ state })).toBe('none on record')
  })

  it('name what became of a file, each in its own way', () => {
    const states = ['added', 'modified', 'deleted', 'renamed'] as const
    expect(states.map((state) => FILE_LETTERS[state]).join('')).toBe('AMDR')
    expect(new Set(states.map(fileStatusText)).size).toBe(4)
  })
})
