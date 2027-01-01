import { useRef } from 'react'
import {
  togglePick,
  withHarnessAnswer,
  type HarnessAnswers,
  type HarnessAsk,
  type HarnessProblem,
  type HarnessQuestion,
} from '@/services/harness-question'
import { answerField, enterAnswers } from '@/lib/answer-press'
import { t } from '~/i18n'
import { useStood } from '~/lib/use-stood'

function problemText(problem: HarnessProblem | undefined): string {
  if (problem === 'number') return t('approval.question.notNumber')
  if (problem === 'integer') return t('approval.question.notWhole')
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
  const typed = useRef(false)
  const stood = useStood(question.id)
  const name = `${formId}-${question.id}`
  const set = (next: HarnessAnswers[string]) =>
    onChange(withHarnessAnswer(answers, question.id, next))
  const hint = problemText(problem)
  const hintId = hint ? `${name}-hint` : undefined
  const head = (
    <>
      <legend className="approval-question__title">
        {question.title}
        {question.required ? (
          <span className="approval-question__required"> {t('approval.question.required')}</span>
        ) : null}
      </legend>
      {question.description ? (
        <p className="approval-question__description">{question.description}</p>
      ) : null}
    </>
  )

  if (question.type === 'choice' || question.type === 'multi_choice') {
    const multi = question.type === 'multi_choice'
    return (
      <fieldset className="approval-question" disabled={disabled}>
        {head}
        {question.choices.map((choice) => (
          <label key={choice.value} className="approval-question__option">
            <input
              type={multi ? 'checkbox' : 'radio'}
              name={name}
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
      <fieldset className="approval-question" disabled={disabled}>
        {head}
        <div className="approval-question__row">
          {[true, false].map((option) => (
            <label key={String(option)} className="approval-question__option">
              <input
                type="radio"
                name={name}
                checked={value === option}
                onChange={() => set(option)}
              />
              <span>{option ? t('approval.question.yes') : t('approval.question.no')}</span>
            </label>
          ))}
        </div>
      </fieldset>
    )
  }

  const numeric = question.type === 'number' || question.type === 'integer'
  return (
    <fieldset className="approval-question" disabled={disabled}>
      {head}
      <input
        ref={answerField}
        className="approval-dialog__reason"
        type={question.secret ? 'password' : 'text'}
        inputMode={numeric ? (question.type === 'integer' ? 'numeric' : 'decimal') : undefined}
        autoComplete="off"
        spellCheck={question.secret ? false : undefined}
        aria-label={question.title}
        aria-invalid={hint ? true : undefined}
        aria-describedby={hintId}
        value={typeof value === 'string' ? value : ''}
        onChange={(e) => {
          if (e.target.value.trim()) typed.current = true
          set(e.target.value)
        }}
        onKeyDown={(e) => {
          // Enter that accepts an input method's word is not the answer yet.
          if (e.nativeEvent.isComposing || e.keyCode === 229) return
          if (e.key !== 'Enter') return
          // Nor one that was on its way when the question came (lib/answer-press.ts). Who
          // has typed means this field, though it may just have moved: for one Enter.
          const meant = typed.current && !e.repeat && stood()
          typed.current = false
          if (meant || enterAnswers(e)) onSubmit()
        }}
      />
      {hint ? (
        <p id={hintId} className="approval-question__problem">
          {hint}
        </p>
      ) : null}
    </fieldset>
  )
}

/**
 * A coding agent's question in the approval dialog (shared logic in
 * services/harness-question; the desktop draws its own form): what it asks,
 * then the questions to answer or the link of its browser step.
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
    <>
      {ask.message ? <p className="approval-dialog__lead">{ask.message}</p> : null}
      {ask.kind === 'url' ? (
        <>
          <a
            className="approval-question__link"
            href={ask.url}
            target="_blank"
            rel="noopener noreferrer"
          >
            {ask.url}
          </a>
          <p className="approval-dialog__meta">{t('approval.question.linkHelp')}</p>
        </>
      ) : (
        <>
          {ask.batches > 1 ? (
            <p className="approval-dialog__meta">
              {t('approval.question.batch')
                .replace('{batch}', String(ask.batch))
                .replace('{batches}', String(ask.batches))}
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
    </>
  )
}
