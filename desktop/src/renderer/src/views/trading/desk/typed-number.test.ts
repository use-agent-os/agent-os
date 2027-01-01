import { describe, expect, it } from 'vitest'
import { plainNumber, positive } from './typed-number'

describe('a typed number', () => {
  it('reads a comma before the decimals as a point', () => {
    expect(positive('12,5')).toBe(12.5)
    expect(positive(' 12,50 ')).toBe(12.5)
    expect(positive('0,025')).toBe(0.025)
    expect(positive('1234,5')).toBe(1234.5)
  })

  it('still reads commas between thousands', () => {
    expect(positive('1,234')).toBe(1234)
    expect(positive('1,234.50')).toBe(1234.5)
    expect(positive('1,234,567')).toBe(1_234_567)
    expect(positive('1,00,000')).toBe(100_000)
  })

  it('refuses what it cannot be sure of', () => {
    for (const text of ['', ' ', 'ten', '1.234,50', '1,2,3', '0', '-5', '12,5,']) {
      expect(positive(text)).toBeNull()
    }
  })

  it('keeps the digits as typed', () => {
    expect(plainNumber('2300')).toBe('2300')
    expect(plainNumber('0.10')).toBe('0.10')
  })
})
