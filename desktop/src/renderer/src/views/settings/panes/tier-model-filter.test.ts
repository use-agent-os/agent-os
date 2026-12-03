import { describe, expect, it } from 'vitest'
import { filterModelOptions } from './tier-model-filter'

const OPTIONS = [
  { id: 'anthropic/claude-sonnet', name: 'Claude Sonnet' },
  { id: 'openai/gpt-5', name: 'GPT 5' },
  { id: 'google/gemini-pro', name: '' },
]

describe('filterModelOptions', () => {
  it('keeps the list and its order for an empty or blank query', () => {
    expect(filterModelOptions(OPTIONS, '')).toBe(OPTIONS)
    expect(filterModelOptions(OPTIONS, '   ')).toBe(OPTIONS)
  })

  it('matches a substring of the id, ignoring case', () => {
    expect(filterModelOptions(OPTIONS, 'GPT').map((o) => o.id)).toEqual(['openai/gpt-5'])
  })

  it('matches the display name too', () => {
    expect(filterModelOptions(OPTIONS, 'sonnet').map((o) => o.id)).toEqual([
      'anthropic/claude-sonnet',
    ])
  })

  it('keeps the order of the matches', () => {
    expect(filterModelOptions(OPTIONS, 'o').map((o) => o.id)).toEqual([
      'anthropic/claude-sonnet',
      'openai/gpt-5',
      'google/gemini-pro',
    ])
  })

  it('returns nothing when nothing matches', () => {
    expect(filterModelOptions(OPTIONS, 'llama')).toEqual([])
  })
})
