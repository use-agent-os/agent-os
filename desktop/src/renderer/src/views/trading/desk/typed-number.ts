/** "1,234" and "1,234.50", and the Indian "1,00,000": commas between groups of digits. */
const GROUPED = /^[1-9]\d{0,2}(,\d{2,3})*,\d{3}(\.\d*)?$/

/**
 * A number typed into a form, with a point for the decimals and no grouping.
 * "12,5" is twelve and a half, as most of Europe types it: dropping the comma
 * would read it as 125. Null for text that could be read in more than one way
 * ("1.234,50") or is no number.
 */
export function plainNumber(text: string): string | null {
  const s = text.trim()
  const plain = GROUPED.test(s) ? s.replace(/,/g, '') : s.replace(',', '.')
  return plain !== '' && Number.isFinite(Number(plain)) ? plain : null
}

/** The number typed, or null when it is none or not above zero. */
export function positive(text: string): number | null {
  const n = Number(plainNumber(text) ?? 0)
  return n > 0 ? n : null
}
