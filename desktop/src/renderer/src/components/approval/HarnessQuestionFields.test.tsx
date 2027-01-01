import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import type { HarnessAsk } from '@/services/harness-question'
import { HarnessQuestionFields } from './HarnessQuestionFields'

const ASK: HarnessAsk = {
  kind: 'form',
  agent: 'Claude Code',
  message: 'Which name?',
  questions: [
    {
      id: 'name',
      type: 'text',
      title: 'Name',
      description: '',
      required: true,
      secret: false,
      choices: [],
    },
  ],
  batch: 1,
  batches: 1,
}

it('does not submit on the Enter that accepts an input method word', () => {
  const onSubmit = vi.fn()
  render(
    <HarnessQuestionFields
      formId="f"
      ask={ASK}
      answers={{ name: '名前' }}
      problems={{}}
      disabled={false}
      onChange={() => {}}
      onSubmit={onSubmit}
    />,
  )
  const box = screen.getByRole('textbox', { name: 'Name' })
  fireEvent.keyDown(box, { key: 'Enter', isComposing: true })
  expect(onSubmit).not.toHaveBeenCalled()
  fireEvent.keyDown(box, { key: 'Enter' })
  expect(onSubmit).toHaveBeenCalledOnce()
})
