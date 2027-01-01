import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import type { HarnessAsk } from '@/services/harness-question'
import { pressClock } from '~/test/press-clock'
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

it('does not submit on the Enter that accepts an input method word', async () => {
  const onSubmit = vi.fn()
  const hand = pressClock()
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
  hand.pause()
  await userEvent.click(box)
  hand.pause()
  fireEvent.keyDown(box, { key: 'Enter', isComposing: true })
  expect(onSubmit).not.toHaveBeenCalled()
  fireEvent.keyDown(box, { key: 'Enter' })
  expect(onSubmit).toHaveBeenCalledOnce()
})
