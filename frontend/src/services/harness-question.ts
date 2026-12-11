/**
 * A coding-agent harness's question (ACP elicitation), read off a pending
 * approval and answered with it. Shared logic for the web console's approval
 * card and the desktop's approval dialog; each draws its own form.
 *
 * The gateway queues the question under the `acp_elicitation` namespace
 * (`agentos/acp/elicitation.py`): `params.mode` is `form` (up to three
 * questions per row, in `params.questions`) or `url` (a browser step at
 * `params.url`). Approving the row with `payload: {content: {<id>: value}}`
 * answers it; denying it, or approving a form without an answer to a required
 * question, declines it.
 */
import type { Approval } from './approval-monitor'

/** The approval namespace harness questions are queued under. */
export const HARNESS_QUESTION_NAMESPACE = 'acp_elicitation'

export type HarnessQuestionType =
  'text' | 'number' | 'integer' | 'boolean' | 'choice' | 'multi_choice'

const QUESTION_TYPES: ReadonlySet<string> = new Set([
  'text',
  'number',
  'integer',
  'boolean',
  'choice',
  'multi_choice',
])

export interface HarnessChoice {
  value: string
  label: string
}

export interface HarnessQuestion {
  id: string
  type: HarnessQuestionType
  title: string
  description: string
  required: boolean
  /** Typed hidden, never prefilled. */
  secret: boolean
  /** The options of a `choice` or `multi_choice` question. */
  choices: HarnessChoice[]
  default?: unknown
}

export interface HarnessForm {
  kind: 'form'
  /** The harness's display name ("Claude Code"). */
  agent: string
  /** What it asks, in its own words. */
  message: string
  questions: HarnessQuestion[]
  /** Which row of a longer form this is (1-based), and how many there are. */
  batch: number
  batches: number
}

export interface HarnessLink {
  kind: 'url'
  agent: string
  message: string
  /** An http(s) link the gateway checked. */
  url: string
}

export type HarnessAsk = HarnessForm | HarnessLink

/** One answer as the form holds it: text (and numbers) as typed, a yes/no, picks. */
export type HarnessValue = string | boolean | string[] | null

export type HarnessAnswers = Record<string, HarnessValue>

/** Why an answer cannot be sent yet. */
export type HarnessProblem = 'required' | 'number' | 'integer'

function record(value: unknown): Record<string, unknown> | null {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null
}

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function readChoices(value: unknown): HarnessChoice[] | null {
  if (value === undefined) return []
  if (!Array.isArray(value)) return null
  const choices: HarnessChoice[] = []
  for (const raw of value) {
    const choice = record(raw)
    if (!choice || typeof choice.value !== 'string') return null
    const label = typeof choice.label === 'string' && choice.label ? choice.label : choice.value
    choices.push({ value: choice.value, label })
  }
  return choices
}

function readQuestion(raw: unknown): HarnessQuestion | null {
  const q = record(raw)
  if (!q) return null
  const id = typeof q.id === 'string' ? q.id : ''
  const type = typeof q.type === 'string' ? q.type : ''
  if (!id || !QUESTION_TYPES.has(type)) return null
  const choices = readChoices(q.choices)
  if (!choices) return null
  if ((type === 'choice' || type === 'multi_choice') && choices.length === 0) return null
  const question: HarnessQuestion = {
    id,
    type: type as HarnessQuestionType,
    title: text(q.title) || id,
    description: text(q.description),
    required: q.required === true,
    secret: q.secret === true,
    choices,
  }
  if (q.default !== undefined && !question.secret) question.default = q.default
  return question
}

function httpUrl(value: unknown): string {
  if (typeof value !== 'string' || !value) return ''
  try {
    const url = new URL(value)
    return url.protocol === 'http:' || url.protocol === 'https:' ? value : ''
  } catch {
    return ''
  }
}

function positive(value: unknown, fallback: number): number {
  return typeof value === 'number' && Number.isInteger(value) && value > 0 ? value : fallback
}

/**
 * The harness question `item` carries, or null when it is not one (or is one
 * this client cannot draw, which is then answered like any approval).
 */
export function harnessAskOf(item: Approval): HarnessAsk | null {
  if ((item.namespace || '') !== HARNESS_QUESTION_NAMESPACE) return null
  const params = record(item.params)
  if (!params) return null
  const agent = text(params.agent)
  const message = text(params.message)
  if (params.mode === 'url') {
    const url = httpUrl(params.url)
    return url ? { kind: 'url', agent, message, url } : null
  }
  if (params.mode !== 'form') return null
  const rawQuestions = Array.isArray(params.questions) ? params.questions : []
  const questions: HarnessQuestion[] = []
  for (const raw of rawQuestions) {
    const question = readQuestion(raw)
    if (!question) return null
    questions.push(question)
  }
  const batches = positive(params.batches, 1)
  const batch = Math.min(positive(params.batch, 1), batches)
  return { kind: 'form', agent, message, questions, batch, batches }
}

/** The form's starting answers: each question's default, where it has a usable one. */
export function initialHarnessAnswers(questions: readonly HarnessQuestion[]): HarnessAnswers {
  const answers: HarnessAnswers = {}
  for (const q of questions) {
    const values = new Set(q.choices.map((c) => c.value))
    const fallback = q.default
    switch (q.type) {
      case 'boolean':
        answers[q.id] = typeof fallback === 'boolean' ? fallback : null
        break
      case 'choice':
        answers[q.id] = typeof fallback === 'string' && values.has(fallback) ? fallback : ''
        break
      case 'multi_choice':
        answers[q.id] = Array.isArray(fallback)
          ? fallback.filter((v): v is string => typeof v === 'string' && values.has(v))
          : []
        break
      default:
        answers[q.id] =
          typeof fallback === 'string' || typeof fallback === 'number' ? String(fallback) : ''
    }
  }
  return answers
}

function isEmpty(value: HarnessValue | undefined): boolean {
  if (value === null || value === undefined) return true
  if (typeof value === 'string') return value.trim() === ''
  if (Array.isArray(value)) return value.length === 0
  return false
}

/** Each question whose answer cannot be sent as it stands, and why. */
export function harnessAnswerProblems(
  questions: readonly HarnessQuestion[],
  answers: HarnessAnswers,
): Record<string, HarnessProblem> {
  const problems: Record<string, HarnessProblem> = {}
  for (const q of questions) {
    const value = answers[q.id]
    if (isEmpty(value)) {
      if (q.required) problems[q.id] = 'required'
      continue
    }
    if (q.type === 'number' || q.type === 'integer') {
      const n = Number(String(value).trim())
      if (!Number.isFinite(n)) problems[q.id] = 'number'
      else if (q.type === 'integer' && !Number.isInteger(n)) problems[q.id] = 'integer'
    }
  }
  return problems
}

/**
 * The approval's `payload` for these answers: `{content: {<id>: value}}`,
 * leaving out questions left empty (the gateway declines the question if a
 * required one is among them, so check `harnessAnswerProblems` first).
 */
export function harnessAnswerPayload(
  questions: readonly HarnessQuestion[],
  answers: HarnessAnswers,
): { content: Record<string, unknown> } {
  const content: Record<string, unknown> = {}
  for (const q of questions) {
    const value = answers[q.id]
    if (value === undefined || isEmpty(value)) continue
    content[q.id] =
      q.type === 'number' || q.type === 'integer' ? Number(String(value).trim()) : value
  }
  return { content }
}

/** `answers` with one question's answer replaced. */
export function withHarnessAnswer(
  answers: HarnessAnswers,
  id: string,
  value: HarnessValue,
): HarnessAnswers {
  return { ...answers, [id]: value }
}

/** `picks` with `value` added or removed (a multi-select's checkbox). */
export function togglePick(picks: HarnessValue | undefined, value: string): string[] {
  const current = Array.isArray(picks) ? picks : []
  return current.includes(value) ? current.filter((v) => v !== value) : [...current, value]
}
