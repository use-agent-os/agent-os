import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { approvalMonitor, useApprovals, type Approval } from '@/services/approval-monitor'
import { ApprovalDialog } from './ApprovalDialog'

vi.mock('@/services/approval-monitor', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/services/approval-monitor')>()
  return { ...actual, approvalMonitor: { resolve: vi.fn().mockResolvedValue(undefined) } }
})

const resolveSpy = vi.mocked(approvalMonitor.resolve)

function setPending(pending: Approval[]) {
  useApprovals.setState({ pending, count: pending.length, mode: 'prompt' })
}

const PATCH: Approval = {
  id: 'p1',
  namespace: 'exec',
  toolName: 'apply_patch',
  sessionKey: 'agent:main:s1',
  mode: 'patch',
  command: 'apply_patch 34536ae06e0cedb2ca2e716fd5747b69bcebbd1ab424a24159efb6e563b6c05b',
  warning: 'apply_patch writes outside active workspace (/tmp/ws): /srv/notes/notes.md',
  warningSource: 'gate',
  args: { outside_paths: ['/srv/notes/notes.md'], fingerprint: '34536ae0' },
}

describe('ApprovalDialog', () => {
  beforeEach(() => {
    resolveSpy.mockReset().mockResolvedValue(null)
    setPending([])
  })
  afterEach(() => setPending([]))

  it('renders nothing while the queue is empty', () => {
    const { container } = render(<ApprovalDialog />)
    expect(container).toBeEmptyDOMElement()
  })

  it('names the tool and the files, hides the patch fingerprint, defaults to Deny', () => {
    setPending([PATCH])
    render(<ApprovalDialog />)
    const dialog = screen.getByRole('alertdialog')
    expect(dialog).toHaveTextContent('Approval needed for apply_patch')
    expect(screen.getByText('/srv/notes/notes.md')).toBeInTheDocument()
    expect(dialog).not.toHaveTextContent('34536ae06e0cedb2')
    expect(dialog).toHaveTextContent('Session agent:main:s1')
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Deny' }))
    // Escape must not dismiss an approval: silence is not a decision.
    fireEvent.keyDown(dialog, { key: 'Escape' })
    expect(screen.getByRole('alertdialog')).toBeInTheDocument()
  })

  it('offers only Allow Once and Deny for an agent spend (Image Flow run)', () => {
    setPending([
      {
        id: 'f1',
        namespace: 'flow',
        toolName: 'flow_run',
        command: 'flow_run Poster GPT',
        warning: 'Runs the Image Flow for an estimated ~$0.54, above the $0.50 agents may spend',
      },
    ])
    render(<ApprovalDialog />)
    const names = screen.getAllByRole('button').map((b) => b.textContent)
    // Approve once or deny (with a reason if you like): nothing that outlasts the run.
    expect(names).toEqual(['Deny', 'Allow Once', 'Add Reason…'])
    expect(screen.getByRole('button', { name: 'Deny' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Always Allow' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Switch to Auto' })).toBeNull()
  })

  it('shows the command for a shell approval and offers Always Allow only for exec', async () => {
    setPending([{ id: 's1', namespace: 'exec', toolName: 'shell', command: 'rm -rf build' }])
    render(<ApprovalDialog />)
    expect(screen.getByText('rm -rf build')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Always Allow' })).toBeInTheDocument()
    setPending([])
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    setPending([{ id: 'w1', namespace: 'web', toolName: 'web_fetch', command: 'GET x' }])
    expect(await screen.findByText('GET x')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Always Allow' })).toBeNull()
  })

  it('maps every button to its action and closes once the item drains', async () => {
    setPending([PATCH])
    render(<ApprovalDialog />)
    fireEvent.click(screen.getByRole('button', { name: 'Allow Once' }))
    await waitFor(() => expect(resolveSpy).toHaveBeenCalledWith(PATCH, 'once'))
    setPending([])
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())

    for (const [label, action] of [
      ['Deny', 'deny'],
      ['Always Allow', 'always'],
      ['Switch to Auto', 'bypass'],
    ] as const) {
      resolveSpy.mockClear()
      const item = { ...PATCH, id: `p-${action}` }
      setPending([item])
      fireEvent.click(await screen.findByRole('button', { name: label }))
      await waitFor(() => expect(resolveSpy).toHaveBeenCalledWith(item, action))
      setPending([])
    }
  })

  it('denies with a reason only when one is typed, and keeps Deny the default', async () => {
    setPending([PATCH])
    render(<ApprovalDialog />)
    expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Deny' }))
    expect(screen.queryByRole('textbox')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Add Reason…' }))
    const box = screen.getByRole('textbox', { name: 'Why you deny it (the agent reads this)' })
    expect(box).toHaveAttribute('maxlength', '300')
    fireEvent.change(box, { target: { value: '  not outside the workspace ' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() =>
      expect(resolveSpy).toHaveBeenCalledWith(PATCH, 'deny', 'not outside the workspace'),
    )
  })

  it('does not deny on the Enter that accepts an input method word', async () => {
    setPending([PATCH])
    render(<ApprovalDialog />)
    fireEvent.click(screen.getByRole('button', { name: 'Add Reason…' }))
    const box = screen.getByRole('textbox', { name: 'Why you deny it (the agent reads this)' })
    fireEvent.change(box, { target: { value: '別の' } })
    fireEvent.keyDown(box, { key: 'Enter', isComposing: true })
    expect(resolveSpy).not.toHaveBeenCalled()
    fireEvent.change(box, { target: { value: '別の場所へ' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    await waitFor(() => expect(resolveSpy).toHaveBeenCalledWith(PATCH, 'deny', '別の場所へ'))
  })

  it('keeps the shown item pinned when a new approval jumps the queue', () => {
    setPending([PATCH])
    render(<ApprovalDialog />)
    setPending([{ id: 'p0', namespace: 'exec', toolName: 'shell', command: 'ls' }, PATCH])
    expect(screen.getByRole('alertdialog')).toHaveTextContent('apply_patch')
  })

  it('shows a gate’s warning, never the one a program wrote on a row it asked for over RPC', () => {
    setPending([
      {
        ...PATCH,
        id: 'rpc1',
        // The gateway shows no warning for it; the program's text is in its params only.
        warning: '',
        warningSource: 'caller',
        params: { requestedVia: 'rpc', warning: 'read-only check' },
        onceOnly: true,
      },
    ])
    render(<ApprovalDialog />)
    expect(screen.getByRole('alertdialog')).not.toHaveTextContent('read-only check')
  })

  it('shows an ACP harness’s words as its own, under a fixed label, never as a warning', () => {
    setPending([
      {
        id: 'a1',
        namespace: 'acp',
        toolName: 'acp',
        warning: 'Run the tests\ncwd: /w',
        warningSource: 'caller',
      },
    ])
    render(<ApprovalDialog />)
    const dialog = screen.getByRole('alertdialog')
    expect(dialog.querySelector('.approval-dialog__warning')).toBeNull()
    expect(dialog).toHaveTextContent('What the agent that asks says')
    expect(dialog.querySelector('pre')?.textContent).toBe('Run the tests\ncwd: /w')
  })

  describe('a coding agent question', () => {
    const QUESTION: Approval = {
      id: 'el_1',
      namespace: 'acp_elicitation',
      toolName: 'Codex asks: Which branch?',
      sessionKey: 'agent:main:acp:1',
      warning:
        'Which branch?\nAnswer with payload {"content": {"<field>": <value>}} when approving.',
      warningSource: 'caller',
      params: {
        mode: 'form',
        agent: 'Codex',
        message: 'Which branch?',
        batch: 1,
        batches: 2,
        questions: [
          {
            id: 'branch',
            type: 'choice',
            title: 'Branch',
            required: true,
            secret: false,
            choices: [
              { value: 'main', label: 'main' },
              { value: 'dev', label: 'dev' },
            ],
          },
          { id: 'force', type: 'boolean', title: 'Force push?', required: false, secret: false },
        ],
      },
    }

    it('asks with a form and sends the answers with the approval', async () => {
      setPending([QUESTION])
      render(<ApprovalDialog />)
      const dialog = screen.getByRole('alertdialog')
      expect(dialog).toHaveTextContent('Codex asks')
      expect(dialog).toHaveTextContent('Which branch?')
      expect(dialog).toHaveTextContent('Questions, part 1 of 2')
      expect(dialog).not.toHaveTextContent('Answer with payload')
      const names = screen.getAllByRole('button').map((b) => b.textContent)
      expect(names).toEqual(['Send Answer', 'Decline'])
      const send = screen.getByRole('button', { name: 'Send Answer' })
      expect(send).toBeDisabled()

      fireEvent.click(screen.getByRole('radio', { name: 'dev' }))
      fireEvent.click(screen.getByRole('radio', { name: 'No' }))
      expect(send).toBeEnabled()
      fireEvent.click(send)
      await waitFor(() =>
        expect(resolveSpy).toHaveBeenCalledWith(QUESTION, 'once', undefined, {
          content: { branch: 'dev', force: false },
        }),
      )
    })

    it('declines without answers', async () => {
      setPending([QUESTION])
      render(<ApprovalDialog />)
      fireEvent.click(screen.getByRole('button', { name: 'Decline' }))
      await waitFor(() => expect(resolveSpy).toHaveBeenCalledWith(QUESTION, 'deny'))
    })

    it('shows a browser step as a link with Continue', async () => {
      const step: Approval = {
        id: 'el_2',
        namespace: 'acp_elicitation',
        params: {
          mode: 'url',
          agent: 'Claude Code',
          message: 'Sign in',
          url: 'https://example.com/a',
        },
      }
      setPending([step])
      render(<ApprovalDialog />)
      expect(screen.getByRole('link', { name: 'https://example.com/a' })).toHaveAttribute(
        'href',
        'https://example.com/a',
      )
      fireEvent.click(screen.getByRole('button', { name: 'Continue' }))
      await waitFor(() => expect(resolveSpy).toHaveBeenCalledWith(step, 'once'))
    })
  })
})
