import { describe, expect, it } from 'vitest'
import {
  approvalCardDetail,
  normalizeElevatedMode,
  permissionChoiceLabel,
  permissionChoiceOptions,
  permissionModeOptions,
  permissionModeTone,
} from './logic'

describe('permissionModeOptions', () => {
  it('lists exactly Ask, Auto and Bypass permissions, in that order', () => {
    expect(permissionModeOptions().map((o) => [o.value, o.label])).toEqual([
      ['ask', 'Ask'],
      ['auto', 'Auto'],
      ['bypass', 'Bypass permissions'],
    ])
  })
  it('describes every mode in a sentence', () => {
    for (const option of permissionModeOptions()) expect(option.desc).toMatch(/\.$/)
  })
  it('never shows the tokens the modes replaced', () => {
    const copy = permissionChoiceOptions('auto')
      .map((o) => `${o.label} ${o.desc}`)
      .join(' ')
    expect(copy).not.toMatch(/elevated|\b(off|on|full)\b/i)
  })
})

describe('permissionChoiceOptions', () => {
  it('puts Default first, then the three modes', () => {
    expect(permissionChoiceOptions().map((o) => o.value)).toEqual([
      'default',
      'ask',
      'auto',
      'bypass',
    ])
    expect(permissionChoiceOptions()[0]!.label).toBe('Default')
  })
  it('names the mode Default stands for when it is known', () => {
    expect(permissionChoiceOptions('ask')[0]!.label).toBe('Default (Ask)')
  })
  it('labels a single choice', () => {
    expect(permissionChoiceLabel('default')).toBe('Default')
    expect(permissionChoiceLabel('bypass')).toBe('Bypass permissions')
  })
})

describe('permissionModeTone', () => {
  it('marks only Bypass permissions as a hazard', () => {
    expect(permissionModeTone('bypass')).toBe('danger')
    expect(permissionModeTone('auto')).toBe('ok')
    expect(permissionModeTone('ask')).toBe('ok')
  })
})

describe('approvalCardDetail', () => {
  it('returns the warning text when present', () => {
    expect(approvalCardDetail({ id: '1', warning: 'danger!' })).toBe('danger!')
  })
  it('pretty-prints args as full JSON', () => {
    expect(approvalCardDetail({ id: '1', args: { a: 1 } })).toBe('{\n  "a": 1\n}')
  })
  it('falls back to params when args is absent', () => {
    expect(approvalCardDetail({ id: '1', params: { b: 2 } })).toBe('{\n  "b": 2\n}')
  })
  it('renders the FULL args JSON with NO 900-char cap (unlike the modal contract)', () => {
    const big = { blob: 'x'.repeat(2000) }
    const out = approvalCardDetail({ id: '1', args: big })
    const expected = JSON.stringify(big, null, 2)
    expect(out).toBe(expected)
    expect(out.length).toBeGreaterThan(900)
    expect(out.endsWith('...')).toBe(false)
  })
  it('returns "" when there is neither warning nor args/params', () => {
    expect(approvalCardDetail({ id: '1' })).toBe('')
  })
})

describe('normalizeElevatedMode', () => {
  it('passes on/bypass/full through', () => {
    expect(normalizeElevatedMode('on')).toBe('on')
    expect(normalizeElevatedMode('bypass')).toBe('bypass')
    expect(normalizeElevatedMode('full')).toBe('full')
  })
  it('clears anything else', () => {
    expect(normalizeElevatedMode('off')).toBe('')
    expect(normalizeElevatedMode('')).toBe('')
    expect(normalizeElevatedMode(null)).toBe('')
  })
})
