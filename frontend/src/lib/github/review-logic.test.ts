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
  duration,
  follows,
  holdOf,
  movedOn,
  refusalOf,
  sameVersion,
  show,
  startsOpen,
} from './review-logic'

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
      'This release cannot change code yet',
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
    const held = refusalOf(refused('work.change_held', { reason: 'not_available' }))
    expect(held.text).toContain('This release cannot change code yet')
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
})
