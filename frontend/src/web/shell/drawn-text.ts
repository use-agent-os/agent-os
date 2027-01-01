// How a request draws text that somebody else chose. The rule: what decides the command
// is in sight or one press away, and nothing in a value can look like another line.
//
// So whatever a browser draws as nothing, as a blank or as a new line is a sign here, and
// a run of it is one sign with its count: 300 spaces would push what follows to the start
// of a line, where the name of a variable stands.

const SIGNS: Record<string, string> = { ' ': '␣', '\n': '↵', '\r': '␍', '\t': '⇥' }

const sign = (char: string): string => SIGNS[char] ?? `\\u{${char.codePointAt(0)!.toString(16)}}`

/** Every run of one character in `text`, as its sign. */
const signs = (text: string): string =>
  text.replace(/(.)\1*/gsu, (run, char: string) => {
    const count = run.length / char.length
    return count > 1 ? `${sign(char)}×${count}` : sign(char)
  })

/** An emoji of several characters, whose joints are out of sight as they should be. */
const EMOJI =
  /\p{Extended_Pictographic}[\u{1f3fb}-\u{1f3ff}]?\ufe0f?(?:\u200d\p{Extended_Pictographic}[\u{1f3fb}-\u{1f3ff}]?\ufe0f?)*/u
/** Controls, direction marks and what is drawn as nothing; blanks other than a space. */
const UNSEEN = /(?! )[\p{Cc}\p{Cf}\p{Z}\p{Default_Ignorable_Code_Point}\u2800]/u

const IN_A_LINE = new RegExp(`(${EMOJI.source})| {4,}|(?:${UNSEEN.source})+`, 'gu')
// A script keeps its lines, and what they are indented with.
const IN_A_COMMAND = new RegExp(
  `(${EMOJI.source})|(?<=[^\\n \\t])[ \\t]{4,}|(?:(?![\\n\\t])${UNSEEN.source})+`,
  'gu',
)

const draw = (text: string, unseen: RegExp): string =>
  text.replace(unseen, (found, emoji?: string) => emoji ?? signs(found))

/** A name or a value: one line. */
export const drawLine = (text: string): string => draw(text, IN_A_LINE)

/** A command, or a script with its lines. */
export const drawCommand = (text: string): string => draw(text, IN_A_COMMAND)
