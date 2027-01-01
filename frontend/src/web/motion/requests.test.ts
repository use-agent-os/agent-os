// The answers of a request never move by an animation, and nothing pushes them slowly:
// what holds one only fades. In the browser a press on an answer is refused for half a
// second after it moved (shell/answer-press.ts).
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { expect, it } from 'vitest'
import { ENTRANCES } from './presets'

interface Rule {
  file: string
  /** What it stands in: `@layer …`, `@media …`, `@keyframes …`. */
  inside: string[]
  selector: string
  styles: Map<string, string>
}

/** Every rule of the stylesheets, in their order. */
function rulesOf(file: string): Rule[] {
  const css = readFileSync(join('src/web/styles', file), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')
  const rules: Rule[] = []
  const open: string[] = []
  let text = ''
  for (const char of css) {
    if (char === '{') {
      open.push(text.replace(/\s+/g, ' ').trim().split('; ').at(-1)!)
      text = ''
    } else if (char === '}') {
      const selector = open.pop()!
      const styles = new Map(
        text.split(';').flatMap((line) => {
          const at = line.indexOf(':')
          return at < 0 ? [] : [[line.slice(0, at).trim(), line.slice(at + 1).trim()] as const]
        }),
      )
      if (styles.size) rules.push({ file, inside: [...open], selector, styles })
      text = ''
    } else text += char
  }
  return rules
}
const rules = readdirSync('src/web/styles')
  .filter((file) => file.endsWith('.css'))
  .flatMap(rulesOf)
const layerOf = (rule: Rule) => rule.inside.find((one) => one.startsWith('@layer'))
const moves = (rule: Rule) =>
  [...rule.styles.keys()].filter((name) => /^(transition|animation)/.test(name))

/** The rules with this selector, alone or in a list. */
function ruled(selector: string): Rule[] {
  const found = rules.filter((rule) => rule.selector.split(', ').includes(selector))
  expect(found.length, selector).toBeGreaterThan(0)
  return found
}

/** What the animation of a selector changes. */
function animates(selector: string): string[] {
  return ruled(selector).flatMap((rule) => {
    const name = (rule.styles.get('animation') ?? rule.styles.get('animation-name'))?.split(' ')[0]
    if (!name || name === 'none') return []
    const frames = rules.filter((one) => one.inside.includes(`@keyframes ${name}`))
    expect(frames.length, name).toBeGreaterThan(0)
    return frames.flatMap((frame) => [...frame.styles.keys()])
  })
}

it.each([
  '.anim-fade-in',
  '.approval-tray',
  ".ib-row > .collapsible[data-open='true'] > *",
  '.anim-leave',
  '.chat-enter:has([data-setup-card])',
])('%s only fades', (selector) => {
  expect(new Set(animates(selector))).toEqual(new Set(['opacity']))
})

it('a notice above the page takes its room at once', () => {
  expect(ruled('.shell-bar').flatMap(moves)).toEqual([])
})

it('a row of the Inbox opens and closes at once', () => {
  expect(ruled('.ib-presence').flatMap(moves)).toEqual([])
  for (const selector of ['.ib-row > .collapsible', '.ib-row > .collapsible > *']) {
    const still = ruled(selector).filter((rule) => rule.styles.get('transition') === 'none')
    expect(still, selector).toHaveLength(1)
  }
})

// The utilities come after the components, and a later layer wins whatever the selector
// says: a component that is to stop or change the movement of a utility stands in neither.
it('no component says how a utility moves from a layer that the utility wins over', () => {
  const utilities = new Set(
    rules
      .filter((rule) => layerOf(rule) === '@layer utilities' && moves(rule).length)
      .flatMap((rule) => rule.selector.match(/\.[a-z][\w-]*/g) ?? []),
  )
  expect(utilities).toContain('.collapsible')
  const lost = rules.filter(
    (rule) =>
      layerOf(rule) === '@layer components' &&
      moves(rule).length &&
      rule.selector.match(/\.[a-z][\w-]*/g)?.some((name) => utilities.has(name)),
  )
  expect(lost.map(({ file, selector }) => `${file}: ${selector}`)).toEqual([])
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
  ['features/settings/sections/approvals.tsx', 2],
  ['features/inbox/InboxPage.tsx', 7],
])('%s has no animation but a fade', (file, fades) => {
  const used = readFileSync(join('src/web', file), 'utf8').match(/\banim-[\w-]+/g) ?? []
  expect(used).toHaveLength(fades)
  for (const name of used) expect(['anim-fade-in', 'anim-leave']).toContain(name)
})

// A row that is skipped is not in the accessibility tree, and its height is a guess.
it('the list of sessions leaves no row out', () => {
  const skips = rules.filter((rule) => rule.styles.has('content-visibility'))
  expect(skips.map((rule) => rule.selector).filter((one) => /session-|data-far/.test(one))).toEqual(
    [],
  )
})
