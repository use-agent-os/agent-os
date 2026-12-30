import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import {
  ago,
  changedParts,
  eventThread,
  FRESH_MS,
  READ_MS,
  freshest,
  githubUrl,
  paceOf,
  plain,
  statusDelay,
  until,
} from './logic'
import { status, ticket } from '@/test/github-work'
import { ADD_AGENT, CONFIG_EXAMPLE, SIGN_IN } from './setup-example'

describe('text and links from GitHub', () => {
  it('links only to https://github.com/', () => {
    expect(githubUrl('https://github.com/acme/site/issues/7')).toBe(
      'https://github.com/acme/site/issues/7',
    )
    for (const url of [
      'http://github.com/acme/site',
      'https://github.com.evil.example/acme',
      'https://evil.example/github.com/',
      'https://user@github.com/acme',
      'https://github.com@evil.example/',
      'https://github.com:8443/acme',
      'https://gist.github.com/acme',
      '//evil.example',
      'javascript:alert(1)//https://github.com/',
      'data:text/html,<script>alert(1)</script>',
      '/acme/site',
      '',
      null,
    ]) {
      expect(githubUrl(url), String(url)).toBeNull()
    }
  })

  it('makes one plain line of a text, without marks that hide or reorder it', () => {
    expect(plain('a\n\n b\u0000\tc')).toBe('a b c')
    expect(plain('safe‮gnp.exe‬ ​x﻿')).toBe('safegnp.exe x')
    expect(plain('a\u00adb\u061cc\u{e0041}\u{e007f}d')).toBe('abcd')
    // Joined emoji stay joined.
    expect(plain('\u{1F469}‍\u{1F4BB}')).toBe('\u{1F469}‍\u{1F4BB}')
    expect(plain(null)).toBe('')
  })

  it('names a thread by its number only in the repository that is read', () => {
    expect(eventThread('acme/site#7', 'Acme/Site')).toBe('#7')
    expect(eventThread('acme/old#7', 'acme/site')).toBe('acme/old#7')
    expect(eventThread('acme/old#7', null)).toBe('acme/old#7')
  })
})

describe('whether GitHub is being read', () => {
  const now = Date.now()
  const at = (read: number | null, next: number | null) =>
    status({
      lastOkAt: read === null ? null : now - read,
      nextPollAt: next === null ? null : now + next,
    })
  const minute = 60_000

  it.each([
    ['a read lately and the next one near', at(20_000, 40_000), 'reading'],
    ['a next read that is just due', at(minute, -2_000), 'reading'],
    ['a pause GitHub asked for', at(4 * minute, 56 * minute), 'waiting'],
    ['an owner who reads once an hour, long after a read', at(50 * minute, 10_000), 'waiting'],
    ['reads that are due and do not come', at(30 * minute, -29 * minute), 'waiting'],
    ['nothing read yet', at(null, 40_000), 'starting'],
    ['a start two days after the last read', at(2 * 24 * 60 * minute, null), 'starting'],
  ])('%s', (_name, value, pace) => {
    expect(paceOf(value, true, now)).toBe(pace)
    // An old answer says nothing about now, however good it was.
    expect(paceOf(value, false, now)).toBe('unknown')
  })

  it.each([
    [15, 'reading'],
    [600, 'reading'],
    [601, 'reading'],
    [700, 'waiting'],
    [900, 'waiting'],
    [1199, 'waiting'],
    [3600, 'waiting'],
  ])('says one thing all through a pause of %i seconds, the read included', (seconds, pace) => {
    // A read is noted a little before it ends, and the pause starts at its end.
    const step = (seconds + 5) * 1000
    const said = new Set<string>()
    for (let gone = 0; gone <= step + 20_000; gone += 5_000) {
      said.add(paceOf(at(gone, step - gone), true, now))
    }
    expect([...said]).toEqual([pace])
  })

  it('draws the line for reads that are due and do not come', () => {
    const late = FRESH_MS + 2 * READ_MS
    expect(paceOf(at(late, -late + 60_000), true, now)).toBe('reading')
    expect(paceOf(at(late + 1, -late + 60_000), true, now)).toBe('waiting')
  })
})

it('takes a ticket that is in two lists once, as it was last changed', () => {
  const before = ticket(7, { stage: 'running', updatedAt: 1 })
  const after = ticket(7, { stage: 'answered', updatedAt: 2 })
  for (const rows of [
    [before, after],
    [after, before],
  ]) {
    expect([...freshest([...rows, ticket(8)]).values()]).toEqual([after, ticket(8)])
  }
})

it('says how long ago and how soon, in steps that do not flicker', () => {
  const now = 1_000_000_000_000
  const seconds = [0, 4, 21, 59, 90, 3599, 3600, 90_000]
  expect(seconds.map((s) => ago(now - s * 1000, now))).toEqual([
    'just now',
    'just now',
    '20s ago',
    '55s ago',
    '1m ago',
    '59m ago',
    '1h ago',
    '1d ago',
  ])
  // Another machine's clock can be ahead.
  expect(ago(now + 60_000, now)).toBe('just now')
  expect([-5, 0, 38, 480, 7200].map((s) => until(now + s * 1000, now))).toEqual([
    'now',
    'now',
    'in 40s',
    'in 8m',
    'in 2h',
  ])
})

describe('reading the state again', () => {
  it('follows the next read, within bounds', () => {
    const now = Date.now()
    expect(statusDelay(status({ nextPollAt: now + 40_000 }), now)).toBe(42_000)
    expect(statusDelay(status({ nextPollAt: now - 90_000 }), now)).toBe(10_000)
    expect(statusDelay(status({ nextPollAt: now + 3_600_000 }), now)).toBe(300_000)
    expect(statusDelay(status({ nextPollAt: null }), now)).toBe(10_000)
    expect(statusDelay(status({ state: 'blocked', nextPollAt: null }), now)).toBe(60_000)
    expect(statusDelay(status({ state: 'off', nextPollAt: null }), now)).toBe(false)
    expect(statusDelay(undefined, now)).toBe(false)
  })

  it('takes the parts a change names, and all of them when it names none', () => {
    expect(changedParts({ reasons: ['tickets', 'source'] })).toEqual(['source', 'tickets'])
    expect(changedParts({ reasons: ['later'] })).toEqual([])
    expect(changedParts({})).toEqual(['source', 'events', 'tickets', 'changes'])
    expect(changedParts(undefined)).toEqual(['source', 'events', 'tickets', 'changes'])
  })
})

it('shows the commands and the config example of docs/github-work.md, word for word', () => {
  const doc = readFileSync('../docs/github-work.md', 'utf8').replace(/\r\n/g, '\n')
  const block = /```toml\n([\s\S]*?)```/.exec(doc)![1]!
  expect(block.replace(/^ {3}/gm, '').trim()).toBe(CONFIG_EXAMPLE.trim())
  const steps = [...doc.matchAll(/```sh\n([\s\S]*?)```/g)].map((found) =>
    found[1]!.replace(/^ {3}/gm, '').trim(),
  )
  expect(steps.slice(0, 2)).toEqual([SIGN_IN.join('\n'), ADD_AGENT.join('\n')])
})
