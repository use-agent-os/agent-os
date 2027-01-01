// The answers of a request never move by an animation, and nothing pushes them slowly:
// what holds one only fades. In the browser a press on an answer is refused for half a
// second after it moved (shell/answer-press.ts).
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, it } from 'vitest'
import { ENTRANCES } from './presets'

const styles = join('src/web', 'styles')
const css = readdirSync(styles)
  .filter((file) => file.endsWith('.css'))
  .map((file) => readFileSync(join(styles, file), 'utf8'))
  .join('\n')

/** What the keyframes of every rule with this selector change. */
function animates(selector: string): string[] {
  const rules = css.split(new RegExp(`\\n *${selector.replace(/[.*[\]()]/g, '\\$&')} \\{`)).slice(1)
  expect(rules.length, selector).toBeGreaterThan(0)
  return rules.flatMap((rule) => {
    const name = /animation(?:-name)?:\s*([\w-]+)/.exec(rule.slice(0, rule.indexOf('}')))?.[1]
    if (!name) return []
    const body = new RegExp(`@keyframes ${name} \\{([\\s\\S]*?)\\n\\}`).exec(css)?.[1]
    expect(body, name).toBeTruthy()
    return [...body!.matchAll(/([\w-]+):/g)].map((found) => found[1]!)
  })
}

it.each([
  '.anim-fade-in',
  '.approval-tray',
  ".ib-row > .collapsible[data-open='true'] > *",
  '.ib-presence > *',
  '.ib-presence[data-leaving]',
  '.chat-enter:has([data-setup-card])',
])('%s only fades', (selector) => {
  expect(new Set(animates(selector))).toEqual(new Set(['opacity']))
})

it('a notice above the page takes its room at once', () => {
  expect(animates('.shell-bar')).toEqual([])
})

it('a page and a conversation only fade', () => {
  for (const what of [ENTRANCES.page, ENTRANCES.transcript])
    expect(Object.keys(what.keyframes)).toEqual(['opacity'])
})

it.each([
  ['features/chat/ApprovalDock.tsx', 1],
  ['features/chat/TradeDock.tsx', 1],
  ['shell/ApprovalTray.tsx', 2],
  ['shell/RequestCard.tsx', 0],
  ['features/settings/sections/approvals.tsx', 1],
])('%s has no animation but a fade', (file, fades) => {
  const used = readFileSync(join('src/web', file), 'utf8').match(/\banim-[\w-]+/g) ?? []
  expect(used).toEqual(Array.from({ length: fades }, () => 'anim-fade-in'))
})
