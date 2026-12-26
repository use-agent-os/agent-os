import { readFileSync } from 'node:fs'
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { useUi } from '~/stores/ui'
import { SearchField } from './SearchField'

// Comments stripped, so prose that mentions a property never matches as one.
const css = readFileSync('src/renderer/src/theme/tokens.css', 'utf8').replace(
  /\/\*[\s\S]*?\*\//g,
  '',
)

describe('sidebar search field', () => {
  it('shows one clear button: its own, with the engine cancel glyph hidden', () => {
    useUi.setState({ sessionQuery: 'reddit' })
    const { container } = render(<SearchField />)
    expect(container.querySelectorAll('button')).toHaveLength(1)
    expect(container.querySelector('label')?.getAttribute('data-clear')).toBe('own')
    expect(css).toMatch(
      /\.mac-search\[data-clear='own'\] input::-webkit-search-cancel-button \{\s*display: none;/,
    )
  })
})
