// The changed lines of one file, as git prints them, with their line numbers.
//
// The text is untrusted and split at `\n` alone: a carriage return inside a line
// stays in it, where it gets a mark, and never starts a line of its own. How long
// a part is comes from its header, so a line that looks like a header is a line.

export interface PatchLine {
  /** `about` and `part`: what git says about the file or the place, not a line of it. */
  kind: 'about' | 'part' | 'add' | 'del' | 'same'
  text: string
  /** Its number in the file before and after; null where it is not in it. */
  old: number | null
  new: number | null
}

const PART = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/
/** Said by the page already: the names, and hashes nobody compares by eye. */
const SAID = /^(?:diff --git |index |--- |\+\+\+ )/

export function parsePatch(text: string): PatchLine[] {
  const raw = text.split('\n')
  if (raw.at(-1) === '') raw.pop()
  const lines: PatchLine[] = []
  const add = (kind: PatchLine['kind'], line: string, numbers: Partial<PatchLine> = {}) =>
    lines.push({ kind, text: line, old: null, new: null, ...numbers })
  let [before, after] = [0, 0]
  /** Lines of the old and the new file still to come in this part. */
  let [oldLeft, newLeft] = [0, 0]
  let header = true
  for (const line of raw) {
    if (oldLeft <= 0 && newLeft <= 0) {
      const part = PART.exec(line)
      header = part ? false : header || line.startsWith('diff --git ')
      if (part) {
        ;[before, after] = [Number(part[1]), Number(part[3])]
        ;[oldLeft, newLeft] = [Number(part[2] ?? 1), Number(part[4] ?? 1)]
        add('part', line)
      } else if (!header || !SAID.test(line)) {
        add('about', line)
      }
      continue
    }
    const rest = line.slice(1)
    if (line[0] === '+') {
      newLeft--
      add('add', rest, { new: after++ })
    } else if (line[0] === '-') {
      oldLeft--
      add('del', rest, { old: before++ })
    } else if (line[0] === '\\') {
      add('about', line)
    } else {
      oldLeft--
      newLeft--
      add('same', rest, { old: before++, new: after++ })
    }
  }
  return lines
}
