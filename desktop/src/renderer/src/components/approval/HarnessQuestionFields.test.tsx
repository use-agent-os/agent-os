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

function show() {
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
  return { onSubmit, hand, box: screen.getByRole('textbox', { name: 'Name' }) }
}

it('does not submit on the Enter that accepts an input method word', async () => {
  const { onSubmit, hand, box } = show()
  hand.pause()
  await userEvent.click(box)
  hand.pause()
  fireEvent.keyDown(box, { key: 'Enter', isComposing: true })
  expect(onSubmit).not.toHaveBeenCalled()
  fireEvent.keyDown(box, { key: 'Enter' })
  expect(onSubmit).toHaveBeenCalledOnce()
})

it('submits what has been typed with one Enter, not with a held one or the next', () => {
  const { onSubmit, hand, box } = show()
  hand.pause()
  fireEvent.input(box, { target: { value: 'ok' } })
  fireEvent.keyDown(box, { key: 'Enter' })
  expect(onSubmit).toHaveBeenCalledOnce()
  hand.pass(100)
  fireEvent.keyDown(box, { key: 'Enter' })
  expect(onSubmit).toHaveBeenCalledOnce()
  fireEvent.input(box, { target: { value: 'okay' } })
  fireEvent.keyDown(box, { key: 'Enter', repeat: true })
  expect(onSubmit).toHaveBeenCalledOnce()
})

it('does not take a space for something typed', () => {
  const { onSubmit, hand, box } = show()
  hand.pause()
  fireEvent.input(box, { target: { value: ' ' }, data: ' ' })
  fireEvent.keyDown(box, { key: 'Enter' })
  expect(onSubmit).not.toHaveBeenCalled()
})
