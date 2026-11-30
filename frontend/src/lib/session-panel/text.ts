// Text from a session or a workspace that is shown in the panel. Pure.

// Bidirectional controls (embeddings, overrides, isolates) can make a file
// name read as another one: `invoice‮fdp.exe` shows as `invoiceexe.pdf`.
const BIDI = /[‪-‮⁦-⁩]/g

/** `text` without bidi control characters, for display; requests keep the raw value. */
export function plain(text: string): string {
  return text.replace(BIDI, '')
}
