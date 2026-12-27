import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { ago, changedParts, eventThread, githubUrl, plain, statusDelay, until } from './logic'
import { status } from '@/test/web-github'
import { CONFIG_EXAMPLE } from './setup-example'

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
    expect(changedParts({})).toEqual(['source', 'events', 'tickets'])
    expect(changedParts(undefined)).toEqual(['source', 'events', 'tickets'])
  })
})

it('shows the config example of docs/github-work.md, word for word', () => {
  const doc = readFileSync('../docs/github-work.md', 'utf8').replace(/\r\n/g, '\n')
  const block = /```toml\n([\s\S]*?)```/.exec(doc)![1]!
  expect(block.replace(/^ {3}/gm, '').trim()).toBe(CONFIG_EXAMPLE.trim())
})
