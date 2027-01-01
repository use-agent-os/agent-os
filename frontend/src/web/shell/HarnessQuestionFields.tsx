import { ExternalLink } from 'lucide-react'
import { t } from '@/i18n'
import '@/i18n/en/webShell'
import {
  togglePick,
  withHarnessAnswer,
  type HarnessAnswers,
  type HarnessAsk,
  type HarnessProblem,
  type HarnessQuestion,
} from '@/services/harness-question'
import { Input } from '@/web/components/ui/input'
import { answerField, enterAnswers } from '@/lib/answer-press'
import { inPieces } from './RequestCard'

const OPTION = 'flex items-start gap-2 text-small [overflow-wrap:anywhere]'

function problemText(problem: HarnessProblem | undefined): string {
  if (problem === 'number') return t('webShell.questionNotNumber')
  if (problem === 'integer') return t('webShell.questionNotWhole')
  return ''
}

function QuestionField({
  formId,
  question,
  answers,
  problem,
  disabled,
  onChange,
  onSubmit,
}: {
  formId: string
  question: HarnessQuestion
  answers: HarnessAnswers
  problem: HarnessProblem | undefined
  disabled: boolean
  onChange: (next: HarnessAnswers) => void
  onSubmit: () => void
}) {
  const value = answers[question.id]
  const name = `${formId}-${question.id}`
  const set = (next: HarnessAnswers[string]) =>
    onChange(withHarnessAnswer(answers, question.id, next))
  const hint = problemText(problem)
  const hintId = hint ? `${name}-hint` : undefined
  const legend = (
    <legend className="mb-1 text-small font-medium [overflow-wrap:anywhere]">
      {question.title}
      {question.required ? (
        <span className="text-text-muted"> {t('webShell.questionRequired')}</span>
      ) : null}
    </legend>
  )
  const description = question.description ? (
    <p className="mb-1 text-small text-text-muted [overflow-wrap:anywhere]">
      {question.description}
    </p>
  ) : null

  if (question.type === 'choice' || question.type === 'multi_choice') {
    const multi = question.type === 'multi_choice'
    return (
      <fieldset disabled={disabled} className="flex min-w-0 flex-col gap-1">
        {legend}
        {description}
        {question.choices.map((choice) => (
          <label key={choice.value} className={OPTION}>
            <input
              type={multi ? 'checkbox' : 'radio'}
              name={name}
              className="mt-0.5"
              checked={
                multi
                  ? Array.isArray(value) && value.includes(choice.value)
                  : value === choice.value
              }
              onChange={() => set(multi ? togglePick(value, choice.value) : choice.value)}
            />
            <span>{choice.label}</span>
          </label>
        ))}
      </fieldset>
    )
  }

  if (question.type === 'boolean') {
    return (
      <fieldset disabled={disabled} className="flex min-w-0 flex-col gap-1">
        {legend}
        {description}
        <div className="flex gap-4">
          {[true, false].map((option) => (
            <label key={String(option)} className={OPTION}>
              <input
                type="radio"
                name={name}
                className="mt-0.5"
                checked={value === option}
                onChange={() => set(option)}
              />
              <span>{option ? t('webShell.questionYes') : t('webShell.questionNo')}</span>
            </label>
          ))}
        </div>
      </fieldset>
    )
  }

  const numeric = question.type === 'number' || question.type === 'integer'
  return (
    <fieldset disabled={disabled} className="flex min-w-0 flex-col gap-1">
      {legend}
      {description}
      <Input
        ref={answerField}
        size="sm"
        type={question.secret ? 'password' : 'text'}
        inputMode={numeric ? (question.type === 'integer' ? 'numeric' : 'decimal') : undefined}
        autoComplete="off"
        spellCheck={question.secret ? false : undefined}
        aria-label={question.title}
        aria-invalid={hint ? true : undefined}
        aria-describedby={hintId}
        value={typeof value === 'string' ? value : ''}
        onChange={(e) => set(e.target.value)}
        onKeyDown={(e) => {
          if (enterAnswers(e)) onSubmit()
        }}
      />
      {hint ? (
        <p id={hintId} className="text-small text-danger">
          {hint}
        </p>
      ) : null}
    </fieldset>
  )
}

/**
 * A coding agent's question on an approval card (services/harness-question):
 * its message, then a form for its questions or the link of its browser step.
 * The card's buttons send or decline it.
 */
export function HarnessQuestionFields({
  formId,
  ask,
  answers,
  problems,
  disabled,
  onChange,
  onSubmit,
}: {
  formId: string
  ask: HarnessAsk
  answers: HarnessAnswers
  problems: Record<string, HarnessProblem>
  disabled: boolean
  onChange: (next: HarnessAnswers) => void
  onSubmit: () => void
}) {
  return (
    <div className="flex min-w-0 flex-col gap-2.5">
      {ask.message ? (
        <p className="text-small whitespace-pre-wrap [overflow-wrap:anywhere]">
          {inPieces(ask.message)}
        </p>
      ) : null}
      {ask.kind === 'url' ? (
        <>
          <a
            href={ask.url}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex min-w-0 items-center gap-1 font-mono text-small text-accent underline-offset-2 [overflow-wrap:anywhere] hover:underline"
          >
            <span className="min-w-0">{ask.url}</span>
            <ExternalLink className="size-3.5 shrink-0" aria-hidden />
          </a>
          <p className="text-small text-text-muted">{t('webShell.questionLinkHelp')}</p>
        </>
      ) : (
        <>
          {ask.batches > 1 ? (
            <p className="text-small text-text-muted">
              {t('webShell.questionBatch', { batch: ask.batch, batches: ask.batches })}
            </p>
          ) : null}
          {ask.questions.map((question) => (
            <QuestionField
              key={question.id}
              formId={formId}
              question={question}
              answers={answers}
              problem={problems[question.id]}
              disabled={disabled}
              onChange={onChange}
              onSubmit={onSubmit}
            />
          ))}
        </>
      )}
    </div>
  )
}
