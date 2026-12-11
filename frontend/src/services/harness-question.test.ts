import { describe, expect, it } from 'vitest'
import type { Approval } from './approval-monitor'
import { approvalDetail } from './approval-monitor'
import {
  harnessAnswerPayload,
  harnessAnswerProblems,
  harnessAskOf,
  initialHarnessAnswers,
  togglePick,
  type HarnessQuestion,
} from './harness-question'

/** A row as `agentos/acp/elicitation.py` queues a form question. */
function formRow(questions: unknown[], over: Record<string, unknown> = {}): Approval {
  return {
    id: 'q1',
    namespace: 'acp_elicitation',
    toolName: 'Claude Code asks: Which database?',
    warning: 'Which database?\n- Engine (required)\nAnswer with payload {"content": {...}}',
    warningSource: 'caller',
    params: {
      mode: 'form',
      agent: 'Claude Code',
      message: 'Which database?',
      questions,
      batch: 1,
      batches: 1,
      ...over,
    },
  }
}

const ENGINE = {
  id: 'engine',
  type: 'choice',
  title: 'Engine',
  required: true,
  secret: false,
  choices: [
    { value: 'pg', label: 'Postgres' },
    { value: 'sqlite', label: 'SQLite' },
  ],
}

describe('harnessAskOf', () => {
  it('reads a form question off an acp_elicitation row', () => {
    const ask = harnessAskOf(formRow([ENGINE], { batch: 2, batches: 3 }))
    expect(ask).toEqual({
      kind: 'form',
      agent: 'Claude Code',
      message: 'Which database?',
      batch: 2,
      batches: 3,
      questions: [
        {
          id: 'engine',
          type: 'choice',
          title: 'Engine',
          description: '',
          required: true,
          secret: false,
          choices: ENGINE.choices,
        },
      ],
    })
  })

  it('reads a browser step with an http(s) link only', () => {
    const row = (url: string): Approval => ({
      id: 'u1',
      namespace: 'acp_elicitation',
      params: { mode: 'url', agent: 'Codex', message: 'Sign in', url },
    })
    expect(harnessAskOf(row('https://example.com/login'))).toEqual({
      kind: 'url',
      agent: 'Codex',
      message: 'Sign in',
      url: 'https://example.com/login',
    })
    expect(harnessAskOf(row('javascript:alert(1)'))).toBeNull()
    expect(harnessAskOf(row('not a url'))).toBeNull()
  })

  it('is null for other namespaces and for a form it cannot draw', () => {
    expect(harnessAskOf({ ...formRow([ENGINE]), namespace: 'acp' })).toBeNull()
    expect(harnessAskOf(formRow([{ ...ENGINE, type: 'file' }]))).toBeNull()
    expect(harnessAskOf(formRow([{ ...ENGINE, choices: [] }]))).toBeNull()
    expect(harnessAskOf({ id: 'x', namespace: 'acp_elicitation' })).toBeNull()
  })

  it('never keeps a default for a secret question', () => {
    const ask = harnessAskOf(
      formRow([{ id: 'token', type: 'text', title: 'Token', secret: true, default: 'leak' }]),
    )
    expect(ask?.kind === 'form' && ask.questions[0]).not.toHaveProperty('default')
  })

  it('makes the approval detail the question, not the gateway answer notes', () => {
    expect(approvalDetail(formRow([ENGINE]))).toBe('Which database?')
  })
})

describe('answers', () => {
  const questions: HarnessQuestion[] = [
    { ...ENGINE, type: 'choice', description: '' },
    {
      id: 'tags',
      type: 'multi_choice',
      title: 'Tags',
      description: '',
      required: false,
      secret: false,
      choices: [
        { value: 'a', label: 'A' },
        { value: 'b', label: 'B' },
      ],
      default: ['b', 'zzz'],
    },
    {
      id: 'ok',
      type: 'boolean',
      title: 'OK?',
      description: '',
      required: true,
      secret: false,
      choices: [],
    },
    {
      id: 'n',
      type: 'integer',
      title: 'Count',
      description: '',
      required: false,
      secret: false,
      choices: [],
      default: 3,
    },
    {
      id: 'note',
      type: 'text',
      title: 'Note',
      description: '',
      required: false,
      secret: false,
      choices: [],
    },
  ]

  it('starts from usable defaults', () => {
    expect(initialHarnessAnswers(questions)).toEqual({
      engine: '',
      tags: ['b'],
      ok: null,
      n: '3',
      note: '',
    })
  })

  it('flags missing required answers and bad numbers', () => {
    const start = initialHarnessAnswers(questions)
    expect(harnessAnswerProblems(questions, start)).toEqual({ engine: 'required', ok: 'required' })
    expect(
      harnessAnswerProblems(questions, { ...start, engine: 'pg', ok: false, n: '2.5' }),
    ).toEqual({ n: 'integer' })
    expect(harnessAnswerProblems(questions, { ...start, engine: 'pg', ok: true, n: 'x' })).toEqual({
      n: 'number',
    })
  })

  it('sends typed values and leaves empty optional answers out', () => {
    const answers = { engine: 'pg', tags: ['a', 'b'], ok: false, n: ' 7 ', note: '' }
    expect(harnessAnswerProblems(questions, answers)).toEqual({})
    expect(harnessAnswerPayload(questions, answers)).toEqual({
      content: { engine: 'pg', tags: ['a', 'b'], ok: false, n: 7 },
    })
  })

  it('toggles a multi-select pick', () => {
    expect(togglePick(['a'], 'b')).toEqual(['a', 'b'])
    expect(togglePick(['a', 'b'], 'a')).toEqual(['b'])
    expect(togglePick(null, 'a')).toEqual(['a'])
  })
})
