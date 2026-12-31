// Whether the NAME of a variable says that its value is a secret, for a list that shows
// variables to be approved. The words are the gateway's own (`_is_credential_name` in
// src/agentos/redact.py; credential-name.test.ts compares the two), and beside them the
// last word of the name, as in GITHUB_TOKEN or DEPLOY_KEY.
//
// A value that is run or read from is never one, whatever else its name says: with
// RESTIC_PASSWORD_COMMAND the command is what one has to see.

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
  'command cmd program helper hook script exec bin path file dir home url uri host name id'.split(
    ' ',
  ),
)

const SPLIT = /[^A-Za-z0-9]+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])/

export function namesSecret(name: string): boolean {
  const words = name
    .split(SPLIT)
    .filter(Boolean)
    .map((word) => word.toLowerCase())
  const last = words.at(-1) ?? ''
  if (NOT_A_SECRET.has(last)) return false
  return (
    WHOLE_NAMES.has(name.trim().toLowerCase()) ||
    LAST_WORDS.has(last) ||
    words.some((word, i) => STRONG_WORDS.has(word) || PAIRS.has(`${word} ${words[i + 1]}`))
  )
}
