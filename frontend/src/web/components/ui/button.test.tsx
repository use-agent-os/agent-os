import { readFileSync } from 'node:fs'
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { Button, buttonVariants } from './button'

const VARIANTS = [
  'primary',
  'secondary',
  'outline',
  'ghost',
  'danger',
  'danger-soft',
  'link',
] as const
const SIZES = ['sm', 'md', 'lg', 'icon', 'icon-sm'] as const
const css = readFileSync('src/web/styles/base.css', 'utf8')

/** The declarations base.css gives a class of the family, in any state. */
function rulesOf(name: string): string {
  return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .filter(([, selector]) => new RegExp(`\\.${name}(?![\\w-])`).test(selector!))
    .map(([, , body]) => body)
    .join('\n')
}

describe('Button', () => {
  it.each(VARIANTS)('%s is flat: no gradient, shadow, glow or outline, in any state', (variant) => {
    for (const size of SIZES) {
      const classes = buttonVariants({ variant, size })
      expect(classes).not.toMatch(
        /gradient|shadow|brightness|blur|(^|[\s:])border|(^|[\s:])outline/,
      )
      expect(classes).toMatch(/(^| )rounded-full( |$)/)
      expect(classes).not.toMatch(/rounded-(?!full)/)
    }
    for (const name of buttonVariants({ variant }).match(/btn-[\w-]+/g) ?? []) {
      expect(rulesOf(name)).toMatch(/background-color: var\(--/)
      expect(rulesOf(name)).not.toMatch(/gradient|shadow|border|outline/)
    }
  })

  it('fills what it should: solid to act, soft beside it, nothing for ghost and link', () => {
    expect(buttonVariants({ variant: 'primary' })).toContain('bg-accent ')
    expect(buttonVariants({ variant: 'danger' })).toContain('bg-danger ')
    for (const variant of ['secondary', 'outline'] as const) {
      expect(buttonVariants({ variant })).toMatch(/ btn-soft /)
    }
    expect(buttonVariants({ variant: 'danger-soft' })).toMatch(/ btn-danger-soft /)
    for (const variant of ['ghost', 'link'] as const) {
      expect(buttonVariants({ variant })).not.toMatch(/(^| )(bg-|btn-soft|btn-danger)/)
    }
  })

  it('keeps an edge in forced colours, as a link too', () => {
    render(
      <Button asChild>
        <a href="/x">Go</a>
      </Button>,
    )
    expect(screen.getByRole('link', { name: 'Go' })).toHaveClass('btn')
    const forced = css.slice(css.indexOf('@media (forced-colors: active)'))
    expect(forced).toMatch(/\.btn \{\s*border: 1px solid ButtonText/)
  })

  it('looks switched on and held open, not at rest', () => {
    const [, on] = /([^{}]*\[aria-pressed='true'\][^{}]*\{[^}]*\})/.exec(css)!
    expect(on).toMatch(/:is\(\.btn-soft, \.btn-ghost\)\[aria-pressed='true'\]/)
    expect(on).toMatch(/background-color: var\(--accent-soft\);\s*color: var\(--accent\)/)
    expect(css).toMatch(/\[data-state='open'\][^{}]*\{\s*background-color: var\(--btn-soft-hover\)/)
  })
})
