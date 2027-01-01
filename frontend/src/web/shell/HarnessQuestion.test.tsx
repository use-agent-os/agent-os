import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { approvalMonitor, type Approval } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { answersFree, renderWeb } from '@/test/render-web'
import { ApprovalCard } from './ApprovalTray'

/** A coding agent's question as the gateway lists it (acp/elicitation.py). */
const QUESTION: Approval = {
  id: 'el_1',
  namespace: 'acp_elicitation',
  toolName: 'Claude Code asks: Pick a database',
  sessionKey: 'agent:main:acp:1',
  warning: 'Pick a database\nAnswer with payload {"content": {"<field>": <value>}} when approving.',
  warningSource: 'caller',
  params: {
    mode: 'form',
    agent: 'Claude Code',
    message: 'Pick a database',
    batch: 1,
    batches: 1,
    questions: [
      {
        id: 'engine',
        type: 'choice',
        title: 'Engine',
        required: true,
        secret: false,
        choices: [
          { value: 'pg', label: 'Postgres' },
          { value: 'sqlite', label: 'SQLite' },
        ],
      },
      { id: 'port', type: 'integer', title: 'Port', required: false, secret: false },
      { id: 'token', type: 'text', title: 'Token', required: false, secret: true },
    ],
  },
}

describe('ApprovalCard with a coding agent question', () => {
  const resolve = vi.spyOn(approvalMonitor, 'resolve')
  beforeEach(() => {
    resolve.mockReset().mockResolvedValue(null)
    useConnection.getState().setState('connected')
  })
  afterEach(() => useConnection.getState().setState('disconnected'))

  it('shows a form instead of Allow / Always / Deny, and sends the answers', async () => {
    renderWeb(<ApprovalCard item={QUESTION} />)
    expect(screen.getByText('Claude Code').parentElement).toHaveTextContent('Claude Code asks')
    expect(screen.getByText('Pick a database')).toBeInTheDocument()
    // The gateway's notes for CLI clients are not shown.
    expect(screen.queryByText(/Answer with payload/)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Allow once' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Add a reason' })).toBeNull()
    expect(screen.getByLabelText('Token')).toHaveAttribute('type', 'password')

    const send = screen.getByRole('button', { name: 'Send answer' })
    // The required choice is still open.
    expect(send).toBeDisabled()
    await userEvent.click(screen.getByRole('radio', { name: 'SQLite' }))
    await userEvent.type(screen.getByLabelText('Port'), '5.5')
    expect(screen.getByText('Enter a whole number.')).toBeInTheDocument()
    expect(send).toBeDisabled()
    await userEvent.clear(screen.getByLabelText('Port'))
    await userEvent.type(screen.getByLabelText('Port'), '5432')
    expect(send).toBeEnabled()

    await answersFree()
    await userEvent.click(send)
    expect(resolve).toHaveBeenCalledWith(QUESTION, 'once', undefined, {
      content: { engine: 'sqlite', port: 5432 },
    })
  })

  it('declines without answers', async () => {
    renderWeb(<ApprovalCard item={QUESTION} />)
    await answersFree()
    await userEvent.click(screen.getByRole('button', { name: 'Decline' }))
    expect(resolve).toHaveBeenCalledWith(QUESTION, 'deny')
  })

  it('shows the link of a browser step and continues once it is done', async () => {
    const step: Approval = {
      id: 'el_2',
      namespace: 'acp_elicitation',
      params: {
        mode: 'url',
        agent: 'Codex',
        message: 'Sign in to the MCP server',
        url: 'https://example.com/oauth',
      },
    }
    renderWeb(<ApprovalCard item={step} />)
    const link = screen.getByRole('link', { name: /example\.com\/oauth/ })
    expect(link).toHaveAttribute('href', 'https://example.com/oauth')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    await answersFree()
    await userEvent.click(screen.getByRole('button', { name: 'Continue' }))
    expect(resolve).toHaveBeenCalledWith(step, 'once')
  })

  it('keeps the usual buttons for an ordinary approval', () => {
    renderWeb(<ApprovalCard item={{ id: 'a1', namespace: 'exec', command: 'ls' }} />)
    expect(screen.getByRole('button', { name: 'Allow once' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Send answer' })).toBeNull()
  })
})
