// Whoever asks chooses the text of a request. None of it may cost more than its length:
// a pattern that tries the same characters again would keep the owner from Deny.
import { describe, expect, it } from 'vitest'
import { looksSecret, namesSecret } from '@/lib/credential-name'
import type { Approval } from '@/services/approval-monitor'
import { drawCommand, drawLine } from './drawn-text'
import { inPieces } from './RequestCard'
import { callerClaims, clip, commandContext, requestSentence } from './request-words'

const fill = (piece: string, n: number) => piece.repeat(Math.ceil(n / piece.length)).slice(0, n)
const TEXTS: Record<string, (n: number) => string> = {
  'quotes in the middle': (n) => `x${fill('\'"', n)}x`,
  colons: (n) => `a://${fill(':', n)}`,
  'colons and signs of an address': (n) => `a://${fill(':x', n)}`,
  slashes: (n) => `x${fill('/', n)}!`,
  dots: (n) => `x/${fill('.', n)}!`,
  'folders and endings': (n) => `${fill('a/b.', n)}!`,
  blanks: (n) => `x${fill(' ', n)}x`,
  'blanks and tabs': (n) => `x${fill(' \t', n)}x`,
  'tabs that indent': (n) => `\n${fill('\t', n)}`,
  breaks: (n) => fill('\n', n),
  'letters with a joint': (n) => fill('a\u200d', n),
  'emoji with a joint': (n) => fill('\u{1f469}\u200d', n),
  'words of a name': (n) => fill('aB_9', n),
}
const asked = (text: string) =>
  ({
    id: 'a',
    namespace: 'exec',
    toolName: text,
    agent: text,
    sessionKey: `agent:${text}`,
    args: { workdir: text, env: { API_TOKEN: text, [text]: text } },
    params: { requestedVia: 'rpc' },
  }) as unknown as Approval
const WORK: Record<string, (text: string) => unknown> = {
  looksSecret,
  namesSecret,
  drawLine,
  drawCommand,
  clip: (text) => clip(text, 40),
  inPieces,
  'the words of a request': (text) => [
    requestSentence(asked(text)),
    callerClaims(asked(text)),
    commandContext(asked(text)),
  ],
}

/** The best of three runs, in milliseconds. */
function cost(work: () => unknown): number {
  const runs = [0, 0, 0].map(() => {
    const start = performance.now()
    work()
    return performance.now() - start
  })
  return Math.min(...runs)
}

const EACH = Object.keys(TEXTS).flatMap((name) => Object.keys(WORK).map((w) => [name, w] as const))

describe('a text that somebody else chose', () => {
  // These take a few milliseconds at most. A pattern that tries the same characters again
  // takes seconds.
  it.each(EACH)('of %s and 100,000 characters takes no time: %s', (name, work) => {
    const text = TEXTS[name]!(100_000)
    expect(cost(() => WORK[work]!(text))).toBeLessThan(250)
  })

  // Longer ones it does not look at, so its patterns are measured below its limit: well
  // under a millisecond, and 10 to 25 with one that tries again.
  it.each(Object.keys(TEXTS))('of %s, as long as a secret may be, takes no time', (name) => {
    const text = TEXTS[name]!(7990)
    expect(text.length).toBeLessThanOrEqual(8000)
    expect(cost(() => looksSecret(text))).toBeLessThan(5)
  })
})
