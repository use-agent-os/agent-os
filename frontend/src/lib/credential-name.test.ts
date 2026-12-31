import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'
import { namesSecret, PAIRS, STRONG_WORDS, WHOLE_NAMES } from './credential-name'

describe('namesSecret', () => {
  it.each([
    'API_TOKEN',
    'GITHUB_TOKEN',
    'OPENAI_API_KEY',
    'DEPLOY_KEY',
    'APISecret',
    'client-secret',
    'DB_PASSWORD',
    'PGPASSWORD',
    'MYSQL_PWD',
    'AWS_SECRET_ACCESS_KEY',
    'GOOGLE_CREDENTIALS',
    'SIGNING_KEY_2',
    'WALLET_MNEMONIC',
  ])('%s holds a secret', (name) => expect(namesSecret(name)).toBe(true))

  // What decides what a command does is always in clear.
  it.each([
    'PATH',
    'LD_PRELOAD',
    'NODE_OPTIONS',
    'GIT_SSH_COMMAND',
    'GIT_ASKPASS',
    'GIT_CONFIG_KEY_0',
    'GIT_CONFIG_VALUE_0',
    'RESTIC_PASSWORD_COMMAND',
    'CREDENTIALS_HELPER',
    'API_KEY_FILE',
    'KEYBOARD_LAYOUT',
    'MONKEY',
    'TOKENIZERS_PARALLELISM',
    'CI',
    '',
  ])('%s does not', (name) => expect(namesSecret(name)).toBe(false))

  it('knows every word the gateway hides values by', () => {
    const source = readFileSync('../src/agentos/redact.py', 'utf8')
    const block = (name: string) =>
      new RegExp(`${name}: frozenset\\[[^=]*= frozenset\\(\\s*\\{([^]*?)\\n    \\}`)
        .exec(source)![1]!
        .replace(/#.*/g, '')
    const words = (text: string) => [...text.matchAll(/"([^"]+)"/g)].map((m) => m[1]!)
    expect(new Set(words(block('_STRONG_NAME_SEGMENTS')))).toEqual(STRONG_WORDS)
    expect(new Set(words(block('_CREDENTIAL_WHOLE_NAMES')))).toEqual(WHOLE_NAMES)
    const pairs = [...block('_QUALIFIED_NAME_PAIRS').matchAll(/\("([^"]+)", "([^"]+)"\)/g)]
    expect(new Set(pairs.map(([, a, b]) => `${a} ${b}`))).toEqual(PAIRS)
  })
})
