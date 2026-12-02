import { describe, expect, it } from 'vitest'
import { codeCopyText } from './code-copy'

const WRAPPED_EMAIL = `Hi team,

Thanks for the careful note, and for reading the guardrails docs closely. The
on-chain angle is interesting, and we see the value for unattended automation
with larger balances.

We are going to pass on this integration for now, and we would rather be
specific about why:

1. A protected wallet changes the wallet's address, and the trading engine,
   ledger, integrity seals, PnL and LP tracking are all keyed to it. This is a
   core change, not a thin adapter.
2. Signing and broadcasting is where we own gas ceilings, nonce handling and
   record-before-send crash safety. Handing that to an external bundler and
   server is a trade-off we are not ready to make.
3. We would end up with two approval systems, and we have not seen a way for a
   person to approve once without weakening one of them.

If this changes on your side (enclave signing live, an independent audit of the
co-signer and policy engine, and a design for single-point approval), please
open an issue describing the interface you would need from the wallet engine.

Best regards
`

const UNWRAPPED_EMAIL = `Hi team,

Thanks for the careful note, and for reading the guardrails docs closely. The on-chain angle is interesting, and we see the value for unattended automation with larger balances.

We are going to pass on this integration for now, and we would rather be specific about why:

1. A protected wallet changes the wallet's address, and the trading engine, ledger, integrity seals, PnL and LP tracking are all keyed to it. This is a core change, not a thin adapter.
2. Signing and broadcasting is where we own gas ceilings, nonce handling and record-before-send crash safety. Handing that to an external bundler and server is a trade-off we are not ready to make.
3. We would end up with two approval systems, and we have not seen a way for a person to approve once without weakening one of them.

If this changes on your side (enclave signing live, an independent audit of the co-signer and policy engine, and a design for single-point approval), please open an issue describing the interface you would need from the wallet engine.

Best regards
`

describe('codeCopyText', () => {
  it('joins the lines a hard wrap broke in a plain prose block', () => {
    expect(codeCopyText(WRAPPED_EMAIL, '')).toBe(UNWRAPPED_EMAIL)
  })

  it('treats text and markdown blocks as prose too', () => {
    for (const language of ['text', 'TXT', 'plaintext', 'markdown', 'md']) {
      expect(codeCopyText(WRAPPED_EMAIL, language)).toBe(UNWRAPPED_EMAIL)
    }
  })

  it('reads CRLF line endings', () => {
    expect(codeCopyText(WRAPPED_EMAIL.replace(/\n/g, '\r\n'), '')).toBe(UNWRAPPED_EMAIL)
  })

  it('copies a block in a programming language verbatim', () => {
    expect(codeCopyText(WRAPPED_EMAIL, 'python')).toBe(WRAPPED_EMAIL)
    expect(codeCopyText(WRAPPED_EMAIL, 'bash')).toBe(WRAPPED_EMAIL)
  })

  it('keeps short lines that were broken on purpose', () => {
    const address = 'Jane Doe\n221B Baker Street\nLondon NW1 6XE\nUnited Kingdom\n'
    expect(codeCopyText(address, '')).toBe(address)
    const signoff =
      'Thanks again for the very detailed write-up, it made the decision much easier.\nBest regards\nThe team\n'
    expect(codeCopyText(signoff, '')).toBe(signoff)
  })

  it('starts a new line at every list item, heading and quote', () => {
    const text = [
      '# Release notes for the version shipping this week to every user',
      'Intro line that is long enough to set the wrap width of this block, ok',
      '- first item of the list that the model wrote out for the reader here',
      '- second item',
      '> a quote that the author put on its own line in the middle of the text',
      'closing words',
    ].join('\n')
    expect(codeCopyText(text, '')).toBe(text)
  })

  it('does not join a line indented differently from its paragraph', () => {
    const text = [
      'A paragraph whose first line runs right up to the wrap width of the',
      '    indented block that the author meant to keep apart from it',
    ].join('\n')
    expect(codeCopyText(text, '')).toBe(text)
  })

  it('copies code, tables and aligned columns verbatim even unlabeled', () => {
    const blocks = [
      'function longFunctionNameForTheTest(argumentOne, argumentTwo, three) {\n  return argumentOne\n}',
      '$ npm --prefix frontend run check -- --reporter verbose --run all-tests\nnpm ok',
      '| column one header text | column two header text | column three header |\n| a | b | c |',
      'NAME                         STATUS      AGE       VERSION       REGION\nnode-one   Ready   3d',
      '┌──────────────────────────────────────────────────────────────┐\n│ box │',
      'const handler = (event) => event.target.value + some.other.value.here.too\nok',
    ]
    for (const block of blocks) expect(codeCopyText(block, '')).toBe(block)
  })

  it('leaves narrow blocks alone', () => {
    const poem = 'Roses are red,\nviolets are blue,\nthis block is narrow\nand stays as it is.'
    expect(codeCopyText(poem, '')).toBe(poem)
  })
})
