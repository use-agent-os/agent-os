// Whether a variable holds a secret, for a list that shows variables to be approved: its
// NAME says so and its VALUE looks like one. Whoever asks chooses both, so in doubt a
// value is in clear, or the mask would be a place to hide what a command does.
//
// The words for a name are the gateway's own (`_is_credential_name` in
// src/agentos/redact.py; credential-name.test.ts compares the two), and beside them the
// last word of the name, as in GITHUB_TOKEN or DEPLOY_KEY. A name of something that is run
// or read from never says so, as RESTIC_PASSWORD_COMMAND.

export const STRONG_WORDS: ReadonlySet<string> = new Set([
  'secret',
  'password',
  'passwd',
  'passphrase',
  'apikey',
  'credential',
  'credentials',
  'authorization',
])

export const PAIRS: ReadonlySet<string> = new Set([
  'api key',
  'api token',
  'api secret',
  'access key',
  'access token',
  'refresh token',
  'id token',
  'auth token',
  'auth key',
  'bearer token',
  'bot token',
  'client secret',
  'private key',
  'secret key',
  'session token',
  'service key',
  'signing key',
  'encryption key',
  'account key',
])

export const WHOLE_NAMES: ReadonlySet<string> = new Set([
  'pgpassword',
  'mysql_pwd',
  'rediscli_auth',
  'mongodb_password',
])

const LAST_WORDS = new Set(['token', 'key', 'pwd', 'pass', 'auth', 'cookie', 'mnemonic'])

/** Names of what is run, or of where something is. */
const NOT_A_SECRET = new Set(
  (
    'command cmd program helper hook script exec bin path file dir home url uri host name id ' +
    'provider providers store override'
  ).split(' '),
)
/** The folder a shell is in, and the functions that bash hands on. */
const NOT_A_SECRET_NAME = /^(?:pwd$|bash_func_)/i

const SPLIT = /[^A-Za-z0-9]+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])/

export function namesSecret(name: string): boolean {
  const words = name
    .split(SPLIT)
    .filter(Boolean)
    .map((word) => word.toLowerCase())
  const last = words.at(-1) ?? ''
  if (NOT_A_SECRET.has(last) || NOT_A_SECRET_NAME.test(name)) return false
  return (
    WHOLE_NAMES.has(name.trim().toLowerCase()) ||
    LAST_WORDS.has(last) ||
    words.some((word, i) => STRONG_WORDS.has(word) || PAIRS.has(`${word} ${words[i + 1]}`))
  )
}

/** Where a secret is, not the secret (`_REFERENCE_VALUE_RE` in src/agentos/redact.py). */
export const REFERENCE =
  /^(?:\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|\$\(.*|`.*|@[^\s]+|os\.(?:getenv|environ)\b.*|process\.env\b.*|System\.getenv\b.*|ENV\[.*|<[^>]*>|(?:x{3,}|\*{3,}|\.{3,}|•{3,})|(?:your|my|the)[-_ ].*|(?:changeme|placeholder|example|redacted|dummy|test|fake|none|null|true|false))$/i

/** A path or a URL (`_LOCATION_VALUE_RE` there). */
export const LOCATION = /^(?:[~.]{0,2}\/|[A-Za-z]:[\\/]|\\\\|[a-z][a-z0-9+.-]*:\/\/)/i

/** A URL that carries a password. The user ends at the first colon: one way to read it. */
const URL_WITH_PASSWORD = /^[a-z][a-z0-9+.-]*:\/\/[^/?#@\s:]*:[^/?#@\s]+@/i
/** The name of a file, alone or in a folder; an option of a command. */
const FILE_OR_OPTION = /^-|^(?:.*[\\/][\w.-]*|[\w-]+)\.[a-z]{1,8}$/i
/** More than one word, or something for a shell to run or to fill in. */
const NOT_ONE_RUN = /[\s$`;|&<>()]/

/** What is longer is no secret that a variable holds. */
const SECRET_MAX = 8000

/** Without the quotes round it. By index: a pattern would try each quote in the middle. */
function unquoted(value: string): string {
  const quote = (i: number) => value[i] === '"' || value[i] === "'"
  let from = 0
  let to = value.length
  while (from < to && quote(from)) from += 1
  while (to > from && quote(to - 1)) to -= 1
  return value.slice(from, to)
}

export function looksSecret(value: string): boolean {
  if (value.length > SECRET_MAX) return false
  const bare = unquoted(value.trim())
  if (!bare || NOT_ONE_RUN.test(bare) || REFERENCE.test(bare)) return false
  if (LOCATION.test(bare)) return URL_WITH_PASSWORD.test(bare)
  return !FILE_OR_OPTION.test(bare)
}
