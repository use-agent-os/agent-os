// Whoever asks chooses the text of a request. None of it may cost more than its length:
// a pattern that tries the same characters again would keep the owner from Deny.
import { describe, expect, it } from 'vitest'
import { looksSecret, namesSecret } from '@/lib/credential-name'
import type { Approval } from '@/services/approval-monitor'
import { drawCommand, drawLine } from './drawn-text'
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
  'the words of a request': (text) => [
    requestSentence(asked(text)),
    callerClaims(asked(text)),
    commandContext(asked(text)),
  ],
}

/** The best of a few runs, each often enough to be measured. */
function cost(work: (text: string) => unknown, text: string): number {
  let best = Infinity
  let times = 1
  for (let run = 0; run < 5; run += 1) {
    const start = performance.now()
    for (let i = 0; i < times; i += 1) work(text)
    const took = performance.now() - start
    best = Math.min(best, took / times)
    if (took < 2) times *= 4
  }
  return best
}

describe('a text that somebody else chose', () => {
  // Four times as long may take four times as long, not sixteen times.
  it.each(
    Object.keys(TEXTS).flatMap((name) => Object.keys(WORK).map((work) => [name, work] as const)),
  )('of %s costs its length: %s', (name, work) => {
    // looksSecret looks at 8,000 characters at most.
    for (const n of work === 'looksSecret' ? [1990, 25_000] : [25_000]) {
      // A machine that is busy elsewhere may spoil a run or two, not all of them.
      let growth = Infinity
      for (let run = 0; run < 6 && growth >= 10; run += 1) {
        const [one, four] = [n, 4 * n].map((length) => cost(WORK[work]!, TEXTS[name]!(length)))
        growth = four! / Math.max(one!, 0.02)
      }
      expect(growth).toBeLessThan(10)
    }
  })
})
