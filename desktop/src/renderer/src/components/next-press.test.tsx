// A button that comes to the place of the one just pressed, and grants something: the
// press that follows was not meant for it (lib/answer-press.ts). Each list of the app
// whose next row does that is here.
import { readFileSync } from 'node:fs'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState, type ReactNode } from 'react'
import { MemoryRouter } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { noteOperatorHello } from '@/lib/operator-standing'
import { approvalMonitor, useApprovals, type Approval } from '@/services/approval-monitor'
import { useConnection } from '@/stores/connection'
import { useSetupProposals } from '@/lib/setup-proposals-store'
import { makeProposal } from '@/test/setup-proposals'
import { pressClock } from '~/test/press-clock'
import { useAttentionPanel } from '~/stores/attention'
import { useGateway } from '~/stores/gateway'
import { RegistryDetail } from '~/views/skills/RegistryDetail'
import { ChannelsPane } from '~/views/settings/panes/ChannelsPane'
import { Orders, UnwrapNote } from '~/views/trading/Orders'
import { ApprovalsRegion } from '~/views/trading/desk/ApprovalsRegion'
import {
  BracketControls,
  MandateControls,
  TriggerControls,
} from '~/views/trading/desk/MissionControls'
import { SkillDetail } from '~/views/skills/SkillDetail'
import { order, WALLET } from '~/views/trading/test-utils'
import type { BracketPayload, MandatePayload, TriggerPayload } from '~/views/trading/types'
import { ApprovalDialog } from './approval/ApprovalDialog'
import { AttentionPanel } from './AttentionPanel'
import { SetupProposalCard } from './setup/SetupProposalCard'

const rpc = vi.hoisted(() => ({
  call: vi.fn(),
  on: () => () => {},
  waitForConnection: async () => {},
}))
vi.mock('@/app/providers', () => ({ useRpc: () => rpc }))
vi.mock('sonner', () => ({
  toast: Object.assign(vi.fn(), { success: vi.fn(), error: vi.fn(), info: vi.fn() }),
}))

const GAPS = [120, 200, 300, 420]
const fixture = (path: string): unknown =>
  JSON.parse(readFileSync(`src/renderer/src/views/trading/desk/__fixtures__/${path}`, 'utf8'))

/** What was granted, in order: two of each wait. */
let granted: string[] = []
const grant = (id: string) => void granted.push(id)

/** A list of two; who is answered is gone from it. */
function Queue({
  children,
}: {
  children: (left: string[], answer: (id: string) => void) => ReactNode
}) {
  const [left, setLeft] = useState(['one', 'two'])
  return children(left, (id) => {
    grant(id)
    setLeft((all) => all.filter((each) => each !== id))
  })
}

const region = { pending: [], settled: [], wallets: [WALLET], deciding: null, focusOrderId: null }
const nothing = () => {}

/** The setup requests that wait, as the chat and the attention panel list them. */
function SetupRequests() {
  const items = useSetupProposals((s) => s.items)
  return Object.values(items)
    .filter((one) => one.status === 'pending')
    .map((one) => <SetupProposalCard key={one.id} proposal={one} />)
}

interface Case {
  /** The button that grants. */
  button: string | RegExp
  ui: ReactNode
  before?(): void
  /** The focus is in it by itself when it comes: ⌘↵ answers too. */
  cmdEnter?: true
}

const requests: Approval[] = ['one', 'two'].map((id) => ({
  ...{ id, namespace: 'exec', toolName: 'bash', command: `make ${id}`, sessionKey: id },
}))
/** Pages that an agent asks to open: answered with "Continue". */
const questions: Approval[] = ['one', 'two'].map((id) => ({
  ...{ id, namespace: 'acp_elicitation', sessionKey: id },
  params: { mode: 'url', agent: 'codex', message: `Open ${id}`, url: `https://example.org/${id}` },
}))
/** Answered elsewhere, or the answer is through. */
const gone = (id: string) =>
  useApprovals.setState((s) => ({ pending: s.pending.filter((one) => one.id !== id) }))
const answering = (pending = requests) => {
  useApprovals.setState({ pending, count: pending.length })
  vi.spyOn(approvalMonitor, 'resolve').mockImplementation(async ({ id }) => {
    grant(id)
    gone(id)
    return null
  })
}

const CASES: Record<string, Case> = {
  'the approval dialog': {
    ...{ button: 'Allow Once', before: () => answering(), ui: <ApprovalDialog /> },
  },
  'the approval dialog, for good': {
    ...{ button: 'Always Allow', before: () => answering(), ui: <ApprovalDialog /> },
  },
  "an agent's question": {
    ...{ button: 'Continue', before: () => answering(questions), ui: <ApprovalDialog /> },
  },
  'the attention panel': {
    button: 'Approve once',
    before: () => {
      answering()
      useAttentionPanel.setState({ open: true })
    },
    ui: <AttentionPanel />,
  },
  'setup requests': {
    button: 'Approve',
    before: () => {
      useSetupProposals.setState({
        supported: true,
        items: Object.fromEntries(
          ['one', 'two'].map((id) => [id, makeProposal({ id, expiresAt: Date.now() + 600_000 })]),
        ),
      })
      noteOperatorHello({ auth: { operator: { proved: true, via: null, presented: false } } })
      rpc.call.mockImplementation(async (method: string, params: { id: string }) => {
        if (method !== 'setup.proposals.approve') return {}
        grant(params.id)
        return { proposal: makeProposal({ id: params.id, status: 'applied', result: {} }) }
      })
    },
    ui: <SetupRequests />,
  },
  'orders of the desk': {
    button: 'Approve',
    cmdEnter: true,
    ui: (
      <Queue>
        {(left, answer) => (
          <ApprovalsRegion
            {...region}
            pending={left.map((orderId) => order({ orderId, valueUsd: 50 }))}
            onApprove={(one) => answer(one.orderId)}
            onReject={nothing}
          />
        )}
      </Queue>
    ),
  },
  'the list of orders': {
    button: 'Approve',
    cmdEnter: true,
    ui: (
      <Queue>
        {(left, answer) => (
          <Orders
            orders={left.map((orderId) => order({ orderId, valueUsd: 50 }))}
            approvalsOnly
            deciding={null}
            onDecide={(one) => answer(one.orderId)}
            showWallet={false}
            highlight={null}
          />
        )}
      </Queue>
    ),
  },
  'recurring buys': {
    button: /^Approve/,
    cmdEnter: true,
    ui: (
      <Queue>
        {(left, answer) => (
          <ApprovalsRegion
            {...region}
            onApprove={nothing}
            onReject={nothing}
            mandates={left.map((id) => ({
              ...(fixture('dca/mandate.json') as MandatePayload).mandate,
              ...{ id, status: 'awaiting_approval' as const },
            }))}
            onApproveMandate={(one) => answer(one.id)}
          />
        )}
      </Queue>
    ),
  },
  'price triggers': {
    button: /^Approve/,
    cmdEnter: true,
    ui: (
      <Queue>
        {(left, answer) => (
          <ApprovalsRegion
            {...region}
            onApprove={nothing}
            onReject={nothing}
            triggers={left.map((id) => ({
              ...(fixture('trigger/trigger.json') as TriggerPayload).trigger,
              ...{ id, status: 'awaiting_approval' as const },
            }))}
            onApproveTrigger={(one) => answer(one.id)}
          />
        )}
      </Queue>
    ),
  },
  brackets: {
    button: /^Approve/,
    cmdEnter: true,
    ui: (
      <Queue>
        {(left, answer) => (
          <ApprovalsRegion
            {...region}
            onApprove={nothing}
            onReject={nothing}
            brackets={left.map((id) => ({
              ...(fixture('bracket/bracket-awaiting.json') as BracketPayload).bracket,
              id,
            }))}
            onApproveBracket={(one) => answer(one.id)}
          />
        )}
      </Queue>
    ),
  },
}

beforeEach(() => {
  vi.restoreAllMocks()
  granted = []
  rpc.call.mockReset().mockResolvedValue({})
  useConnection.setState({ state: 'connected' })
  useGateway.setState({ status: { state: 'running', pid: null, url: null, error: null } })
  useApprovals.setState({ pending: [], count: 0 })
  useAttentionPanel.setState({ open: false })
})

const show = (ui: ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  )

/** What a hand finds there now: the first one. */
const first = (name: string | RegExp) => screen.getAllByRole('button', { name })[0]!
/** The answer to the first is through, and the next can be pressed. */
const settled = async (name: string | RegExp, left: number) => {
  await waitFor(() => expect(screen.getAllByRole('button', { name })).toHaveLength(left))
  await waitFor(() => expect(first(name)).toBeEnabled())
}

describe.each(Object.entries(CASES))('%s', (_, { button, ui, before }) => {
  it.each(GAPS)('two clicks, %i ms apart, grant only the first', async (gap) => {
    before?.()
    const hand = pressClock()
    show(ui)
    await waitFor(() => first(button))
    const count = screen.getAllByRole('button', { name: button }).length
    hand.pause()
    fireEvent.click(first(button))
    await waitFor(() => expect(granted).toEqual(['one']))
    await settled(button, Math.max(count - 1, 1))
    hand.pass(gap)
    fireEvent.click(first(button))
    await act(async () => {})
    expect(granted).toEqual(['one'])
    // A press of its own grants the second.
    hand.pause()
    fireEvent.click(first(button))
    await waitFor(() => expect(granted).toEqual(['one', 'two']))
  })
})

/** ⌘↵ in the first ask, which has the focus by itself when it comes. */
const cmdEnter = (init: KeyboardEventInit = {}) => {
  if (!document.activeElement?.closest('article, [data-testid="order-row"]'))
    first(/^Reject/).focus()
  fireEvent.keyDown(document.activeElement!, { key: 'Enter', metaKey: true, ...init })
}

describe.each(Object.entries(CASES).filter(([, one]) => one.cmdEnter))(
  '%s, with ⌘↵',
  (_, { button, ui }) => {
    const click = () => fireEvent.click(first(button))
    it.each(
      GAPS.flatMap((gap) => [
        ['two ⌘↵', gap, cmdEnter, cmdEnter] as const,
        ['a click and ⌘↵', gap, click, cmdEnter] as const,
        ['⌘↵ and a click', gap, cmdEnter, click] as const,
      ]),
    )('%s, %i ms apart, grant only the first', (__, gap, one, two) => {
      const hand = pressClock()
      show(ui)
      hand.pause()
      one()
      expect(granted).toEqual(['one'])
      hand.pass(gap)
      two()
      expect(granted).toEqual(['one'])
      // A press of its own grants the second.
      hand.pause()
      two()
      expect(granted).toEqual(['one', 'two'])
    })

    it('a ⌘↵ that is held never answers the next one', () => {
      const hand = pressClock()
      show(ui)
      hand.pause()
      cmdEnter()
      for (let held = 0; held < 2000; held += 50) {
        hand.pass(50)
        cmdEnter({ repeat: true })
      }
      expect(granted).toEqual(['one'])
      hand.pass(200)
      cmdEnter()
      expect(granted).toEqual(['one'])
      hand.pause()
      cmdEnter()
      expect(granted).toEqual(['one', 'two'])
    })

    it('an ask that has just come under the focus is not answered yet', () => {
      const hand = pressClock()
      show(ui)
      hand.pass(200)
      cmdEnter()
      expect(granted).toEqual([])
      hand.pause()
      cmdEnter()
      expect(granted).toEqual(['one'])
    })
  },
)

describe('⌘↵ on the trading desk', () => {
  it('counts also while the answer before is on its way', async () => {
    let arrive = () => {}
    function Slow() {
      const [left, setLeft] = useState(['one', 'two'])
      const [deciding, setDeciding] = useState<string | null>(null)
      return (
        <ApprovalsRegion
          {...region}
          deciding={deciding}
          pending={left.map((orderId) => order({ orderId, valueUsd: 50 }))}
          onReject={nothing}
          onApprove={({ orderId }) => {
            grant(orderId)
            setDeciding(orderId)
            return new Promise<void>((resolve) => {
              arrive = () => {
                setDeciding(null)
                setLeft((all) => all.filter((each) => each !== orderId))
                resolve()
              }
            })
          }}
        />
      )
    }
    const hand = pressClock()
    show(<Slow />)
    hand.pause()
    cmdEnter()
    expect(granted).toEqual(['one'])
    // The button is off and the focus may be nowhere: a press all the same.
    hand.pass(300)
    fireEvent.keyDown(document.body, { key: 'Enter', metaKey: true })
    hand.pass(50)
    await act(async () => arrive())
    hand.pass(250)
    cmdEnter()
    expect(granted).toEqual(['one'])
    hand.pause()
    cmdEnter()
    expect(granted).toEqual(['one', 'two'])
  })

  it.each(GAPS)('does not confirm what a click armed %i ms before', (gap) => {
    const onApprove = vi.fn()
    const hand = pressClock()
    show(
      <ApprovalsRegion
        {...region}
        pending={[order({ orderId: 'big', valueUsd: 900 })]}
        onApprove={onApprove}
        onReject={nothing}
      />,
    )
    hand.pause()
    fireEvent.click(first('Approve'))
    expect(first(/^Click again/)).toBeInTheDocument()
    hand.pass(gap)
    cmdEnter()
    expect(onApprove).not.toHaveBeenCalled()
    hand.pause()
    cmdEnter()
    expect(onApprove).toHaveBeenCalledTimes(1)
  })

  it.each(GAPS)('on an order and %i ms later on a recurring buy answers one', (gap) => {
    const mandate = (fixture('dca/mandate.json') as MandatePayload).mandate
    const hand = pressClock()
    show(
      <ApprovalsRegion
        {...region}
        pending={[order({ orderId: 'the order', valueUsd: 50 })]}
        mandates={[{ ...mandate, id: 'the buy', status: 'awaiting_approval' }]}
        onApprove={({ orderId }) => grant(orderId)}
        onApproveMandate={({ id }) => grant(id)}
        onReject={nothing}
      />,
    )
    const on = (card: string) =>
      fireEvent.keyDown(screen.getByTestId(card), { key: 'Enter', metaKey: true })
    hand.pause()
    on('approval-card')
    hand.pass(gap)
    on('mandate-card')
    expect(granted).toEqual(['the order'])
    hand.pause()
    on('mandate-card')
    expect(granted).toEqual(['the order', 'the buy'])
  })
})

/** An answer that takes so long, and a second press so long after the first: no pause between. */
const ANSWERS = [
  ...GAPS.map((gap) => [20, gap] as const),
  [250, 300] as const,
  [550, 600] as const,
  [900, 1300] as const,
]

describe('Buy now of a recurring buy, enabled again when the answer is there', () => {
  const { mandate } = fixture('dca/mandate.json') as MandatePayload
  let arrive = () => {}
  function Buy() {
    const [busy, setBusy] = useState(false)
    const run = () => {
      grant('a buy')
      setBusy(true)
      arrive = () => setBusy(false)
    }
    return <MandateControls mandate={{ ...mandate, status: 'active' }} busy={busy} onRun={run} />
  }

  it.each(ANSWERS)('an answer after %i ms, a second click after %i ms', (takes, gap) => {
    const hand = pressClock()
    show(<Buy />)
    hand.pause()
    fireEvent.click(first('Buy now'))
    hand.pass(takes)
    act(() => arrive())
    hand.pass(gap - takes)
    fireEvent.click(first('Buy now'))
    expect(granted).toEqual(['a buy'])
    hand.pause()
    fireEvent.click(first('Buy now'))
    expect(granted).toEqual(['a buy', 'a buy'])
  })

  it('buys once however often it is pressed without a pause', () => {
    const hand = pressClock()
    show(<Buy />)
    hand.pause()
    for (let i = 0; i < 5; i++) {
      fireEvent.click(first('Buy now'))
      act(() => arrive())
      hand.pass(300)
    }
    expect(granted).toEqual(['a buy'])
  })

  it('leaves the next Tab where it would go', () => {
    const hand = pressClock()
    show(<Buy />)
    hand.pause()
    const before = first('Buy now')
    fireEvent.click(before)
    act(() => arrive())
    // The same element: a browser begins the next Tab at it, and not before it.
    expect(first('Buy now')).toBe(before)
  })

  it('takes one Enter of a hand that came with Tab', async () => {
    const hand = pressClock()
    show(<Buy />)
    const user = userEvent.setup()
    hand.pause()
    while (document.activeElement !== first('Buy now')) await user.tab()
    hand.pause()
    await user.keyboard('{Enter}')
    expect(granted).toEqual(['a buy'])
  })
})

describe('a button that asks in its own place, and then trades', () => {
  const { trigger } = fixture('trigger/trigger.json') as TriggerPayload
  const { bracket } = fixture('bracket/bracket.json') as BracketPayload
  const ASKS: Record<string, { ui: ReactNode; id: string }> = {
    'Fire now of a trigger': {
      ui: <TriggerControls trigger={trigger} busy={false} onFire={() => grant('fire')} />,
      id: 'trigger-fire',
    },
    'Sell now of a bracket': {
      ui: <BracketControls bracket={bracket} busy={false} onFire={() => grant('fire')} />,
      id: 'bracket-fire',
    },
  }

  it.each(
    Object.entries(ASKS).flatMap(([name, one]) => GAPS.map((gap) => ({ name, gap, ...one }))),
  )('$name: a second click after $gap ms does nothing, one after a pause acts', (one) => {
    const hand = pressClock()
    show(one.ui)
    hand.pause()
    fireEvent.click(screen.getByTestId(one.id))
    hand.pass(one.gap)
    fireEvent.click(screen.getByTestId(one.id))
    expect(granted).toEqual([])
    hand.pause()
    fireEvent.click(screen.getByTestId(one.id))
    expect(granted).toEqual(['fire'])
  })
})

describe('Resume, which comes to the place of Pause and trades by itself', () => {
  const at = (status: string) => ({
    mandate: { ...(fixture('dca/mandate.json') as MandatePayload).mandate, status } as never,
    trigger: { ...(fixture('trigger/trigger.json') as TriggerPayload).trigger, status } as never,
    bracket: { ...(fixture('bracket/bracket.json') as BracketPayload).bracket, status } as never,
  })
  const ROWS = {
    'a recurring buy': (paused: boolean, on: { onPause(): void; onResume(): void }) => (
      <MandateControls mandate={at(paused ? 'paused' : 'active').mandate} busy={false} {...on} />
    ),
    'a trigger': (paused: boolean, on: { onPause(): void; onResume(): void }) => (
      <TriggerControls trigger={at(paused ? 'paused' : 'armed').trigger} busy={false} {...on} />
    ),
    'a bracket': (paused: boolean, on: { onPause(): void; onResume(): void }) => (
      <BracketControls bracket={at(paused ? 'paused' : 'armed').bracket} busy={false} {...on} />
    ),
  }
  function Row({ row }: { row: keyof typeof ROWS }) {
    const [paused, setPaused] = useState(false)
    const set = (to: boolean) => () => {
      grant(to ? 'pause' : 'resume')
      setPaused(to)
    }
    return ROWS[row](paused, { onPause: set(true), onResume: set(false) })
  }

  it.each(
    Object.keys(ROWS).flatMap((row) => GAPS.map((gap) => [row as keyof typeof ROWS, gap] as const)),
  )('%s: a second click %i ms after Pause', (row, gap) => {
    const hand = pressClock()
    show(<Row row={row} />)
    hand.pass(600)
    fireEvent.click(first('Pause'))
    hand.pass(gap)
    fireEvent.click(first('Resume'))
    expect(granted).toEqual(['pause'])
    hand.pause()
    fireEvent.click(first('Resume'))
    expect(granted).toEqual(['pause', 'resume'])
  })
})

it.each(ANSWERS)(
  'Unwrap: an answer after %i ms, a second click after %i ms',
  async (takes, gap) => {
    let arrive = () => {}
    rpc.call.mockImplementation(
      () =>
        new Promise((resolve) => {
          arrive = () => resolve({ order: {} })
        }),
    )
    const unwraps = () =>
      rpc.call.mock.calls.filter(([method]) => method === 'trading.unwrap').length
    const hand = pressClock()
    show(<UnwrapNote chainId={8453} wallet={WALLET.address} amount="1" />)
    hand.pause()
    fireEvent.click(screen.getByTestId('unwrap'))
    await waitFor(() => expect(screen.getByTestId('unwrap')).toBeDisabled())
    hand.pass(takes)
    await act(async () => arrive())
    await waitFor(() => expect(screen.getByTestId('unwrap')).toBeEnabled())
    hand.pass(gap - takes)
    fireEvent.click(screen.getByTestId('unwrap'))
    await act(async () => {})
    expect(unwraps()).toBe(1)
    hand.pause()
    fireEvent.click(screen.getByTestId('unwrap'))
    await act(async () => {})
    expect(unwraps()).toBe(2)
  },
)

describe('a question with a field', () => {
  /** Both with a field of the same name, which may stay empty. */
  const asks: Approval[] = ['one', 'two'].map((id) => ({
    ...{ id, namespace: 'acp_elicitation', sessionKey: id },
    params: {
      ...{ mode: 'form', agent: 'codex', message: `Question ${id}` },
      questions: [{ id: 'name', title: 'Name', type: 'text', required: false }],
    },
  }))
  const field = () => screen.getByRole('textbox', { name: 'Name' })
  const answers = () =>
    vi.mocked(approvalMonitor.resolve).mock.calls.map(([item, , , payload]) => [item.id, payload])

  it.each([60, ...GAPS])('an Enter %i ms after it came does not send it', async (gap) => {
    answering(asks)
    const hand = pressClock()
    show(<ApprovalDialog />)
    expect(field()).toHaveFocus()
    hand.pass(gap)
    await userEvent.setup().keyboard('{Enter}')
    expect(answers()).toEqual([])
  })

  it('sends at once what has been typed', async () => {
    answering(asks)
    const hand = pressClock()
    show(<ApprovalDialog />)
    hand.pause()
    await userEvent.setup().keyboard('ok{Enter}')
    expect(answers()).toEqual([['one', { content: { name: 'ok' } }]])
  })

  it('sends what has been typed though the field has just moved, but not at once when it came', async () => {
    let y = 0
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(
      () => new DOMRect(0, y, 200, 24),
    )
    answering(asks)
    const hand = pressClock()
    show(<ApprovalDialog />)
    const user = userEvent.setup()
    hand.pass(300)
    await user.keyboard('ok{Enter}')
    expect(answers()).toEqual([])
    hand.pass(300)
    y = 40
    await user.keyboard('!{Enter}')
    expect(answers()).toEqual([['one', { content: { name: 'ok!' } }]])
    vi.restoreAllMocks()
  })

  it('leaves nothing for the next one, not the focus and not the text', async () => {
    answering(asks)
    const hand = pressClock()
    show(<ApprovalDialog />)
    const user = userEvent.setup()
    hand.pause()
    await user.keyboard('abc')
    act(() => gone('one'))
    expect(screen.getByText('Question two')).toBeInTheDocument()
    expect(field()).toHaveValue('')
    expect(field()).not.toHaveFocus()
    hand.pause()
    await user.keyboard('def{Enter}')
    expect(answers()).toEqual([])
    hand.pause()
    await user.click(field())
    hand.pause()
    await user.keyboard('two{Enter}')
    expect(answers()).toEqual([['two', { content: { name: 'two' } }]])
  })
})

describe('"Install via …" of what a skill is missing', () => {
  const ALL = ['alpha', 'beta', 'gamma']
  let arrive = () => {}
  function Skill() {
    const [missing, setMissing] = useState(ALL)
    const [busy, setBusy] = useState<string | null>(null)
    const skill = {
      ...{ name: 'demo', eligible: false, missing: { bins: missing }, missing_bins: missing },
      install: ALL.map((id) => ({ id, kind: 'npm', label: id, bins: [id] })),
    }
    // What is missing is listed above, a line each.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      const row = [...document.querySelectorAll('.sk-install')].findIndex((r) => r.contains(this))
      return new DOMRect(0, (missing.length + Math.max(row, 0)) * 40, 90, 24)
    })
    return (
      <SkillDetail
        skill={skill as never}
        busyKeys={new Set(busy ? [`deps:demo:${busy}`] : [])}
        {...{ onUse: nothing, onUpdate: nothing, onRemove: nothing, onSetEnv: nothing }}
        onInstallDeps={(id) => {
          grant(id)
          setBusy(id)
          arrive = () => {
            setBusy(null)
            setMissing((all) => all.filter((each) => each !== id))
          }
        }}
      />
    )
  }
  const option = (n: number) => screen.getAllByRole('button', { name: /^Install via/ })[n]!
  afterEach(() => vi.restoreAllMocks())

  it.each(ANSWERS)('ready after %i ms, a second click after %i ms', async (takes, gap) => {
    const hand = pressClock()
    show(<Skill />)
    hand.pause()
    const place = option(0).getBoundingClientRect().y
    fireEvent.click(option(0))
    hand.pass(takes)
    act(() => arrive())
    // The next one is where the hand is.
    expect(option(1).getBoundingClientRect().y).toBe(place)
    hand.pass(gap - takes)
    fireEvent.click(option(1))
    expect(granted).toEqual(['alpha'])
    await new Promise(requestAnimationFrame) // It is seen where it came to.
    hand.pause()
    fireEvent.click(option(1))
    expect(granted).toEqual(['alpha', 'beta'])
  })
})

describe('the approval dialog, which stays for the next request', () => {
  it.each([
    [550, 600],
    [550, 700],
    [550, 900],
    [900, 950],
    [900, 1100],
    [900, 1300],
  ])('an answer that takes %i ms, and a click after %i ms', async (takes, gap) => {
    answering()
    let arrive = () => {}
    vi.mocked(approvalMonitor.resolve).mockImplementation(({ id }) => {
      grant(id)
      return new Promise((resolve) => {
        arrive = () => {
          gone(id)
          resolve(null)
        }
      })
    })
    const hand = pressClock()
    show(<ApprovalDialog />)
    hand.pause()
    fireEvent.click(first('Allow Once'))
    hand.pass(takes)
    await act(async () => arrive())
    expect(screen.getByText('make two')).toBeInTheDocument()
    hand.pass(gap - takes)
    fireEvent.click(first('Allow Once'))
    expect(granted).toEqual(['one'])
    hand.pause()
    fireEvent.click(first('Allow Once'))
    expect(granted).toEqual(['one', 'two'])
  })

  it.each([60, 300])('a click %i ms after the request was answered elsewhere', (gap) => {
    answering()
    const hand = pressClock()
    show(<ApprovalDialog />)
    hand.pause()
    act(() => gone('one'))
    hand.pass(gap)
    fireEvent.click(first('Allow Once'))
    expect(granted).toEqual([])
    hand.pause()
    fireEvent.click(first('Allow Once'))
    expect(granted).toEqual(['two'])
  })

  const [command, question] = [requests[0]!, { ...questions[1]!, id: 'two' }]
  /** The focus is on *name*, and the request is answered elsewhere. */
  const leaveFrom = async (name: string) => {
    const hand = pressClock()
    show(<ApprovalDialog />)
    const user = userEvent.setup()
    hand.pause()
    while (document.activeElement !== first(name)) await user.tab()
    act(() => gone('one'))
    return { hand, user }
  }

  it.each([
    ...['Deny', 'Allow Once', 'Always Allow', 'Switch to Auto'].flatMap((name) => [
      { name, from: command, to: requests[1]!, deny: 'Deny' },
      { name, from: command, to: question, deny: 'Decline' },
    ]),
    ...['Decline', 'Continue'].flatMap((name) => [
      { name, from: questions[0]!, to: requests[1]!, deny: 'Deny' },
      { name, from: questions[0]!, to: question, deny: 'Decline' },
    ]),
  ])(
    'answered elsewhere with the focus on $name: $deny has it',
    async ({ name, from, to, deny }) => {
      answering([from, to])
      const { hand, user } = await leaveFrom(name)
      expect(first(deny)).toHaveFocus()
      hand.pause()
      await user.keyboard('{Enter}')
      expect(vi.mocked(approvalMonitor.resolve).mock.calls).toEqual([[to, 'deny']])
    },
  )

  it('a focus that is not on an answer stays where it is', async () => {
    answering()
    await leaveFrom('Add Reason…')
    expect(screen.getByText('make two')).toBeInTheDocument()
    expect(first('Add Reason…')).toHaveFocus()
  })

  it.each(['Allow Once', 'Deny'])(
    'a second Return after one on %s answers nothing',
    async (name) => {
      answering()
      const hand = pressClock()
      show(<ApprovalDialog />)
      const user = userEvent.setup()
      hand.pause()
      while (document.activeElement !== first(name)) await user.tab()
      hand.pause()
      await user.keyboard('{Enter}')
      expect(screen.getByText('make two')).toBeInTheDocument()
      await user.keyboard('{Enter}')
      expect(granted).toEqual(['one'])
    },
  )

  it('Deny has the focus when it opens, and the first Return denies at once', async () => {
    answering()
    pressClock()
    show(<ApprovalDialog />)
    expect(first('Deny')).toHaveFocus()
    await userEvent.setup().keyboard('{Enter}')
    expect(approvalMonitor.resolve).toHaveBeenCalledWith(requests[0], 'deny')
  })
})

describe('a setup request', () => {
  const proposal = (extra: Parameters<typeof makeProposal>[0]) =>
    makeProposal({ id: 'one', expiresAt: Date.now() + 600_000, ...extra })
  const asked = () => rpc.call.mock.calls.map(([method]) => method as string)
  beforeEach(() =>
    noteOperatorHello({ auth: { operator: { proved: true, via: null, presented: false } } }),
  )

  it.each(GAPS)('is not denied by the second click, %i ms after the first', async (gap) => {
    const hand = pressClock()
    show(<SetupProposalCard proposal={proposal({})} />)
    hand.pause()
    fireEvent.click(first('Deny'))
    hand.pass(gap)
    fireEvent.click(first('Deny request'))
    expect(asked()).not.toContain('setup.proposals.deny')
    hand.pause()
    fireEvent.click(first('Deny request'))
    await waitFor(() => expect(asked()).toContain('setup.proposals.deny'))
  })

  it('is not undone by a press that comes before the card has stood there', async () => {
    const hand = pressClock()
    const applied = proposal({
      ...{ status: 'applied', kind: 'proposal', result: { warnings: [], restartRequired: false } },
      decidedBy: { kind: 'operator', connId: 'auto:desktop', surface: 'auto', origin: 'desktop' },
    })
    show(<SetupProposalCard proposal={applied} />)
    hand.pass(200)
    fireEvent.click(first('Undo'))
    expect(asked()).not.toContain('setup.proposals.revert')
    hand.pause()
    fireEvent.click(first('Undo'))
    await waitFor(() => expect(asked()).toContain('setup.proposals.revert'))
  })
})

describe('Settings › Channels', () => {
  /** A Telegram channel for which two people wait. */
  async function openPane() {
    let waiting = [
      { sender_id: 'one', username: 'anna' },
      { sender_id: 'two', username: 'ben' },
    ]
    const asked: string[] = []
    rpc.call.mockImplementation(async (method: string, params: { senderId?: string }) => {
      switch (method) {
        case 'channels.status':
          return { channels: [{ name: 'tg', type: 'telegram', status: 'running' }] }
        case 'channels.pairing.list':
          return { channels: [{ name: 'tg', pending: waiting, paired: [] }] }
        case 'config.snapshot':
          return { revision: 'r', config: {}, catalog: { channels: [] } }
        case 'channels.pairing.approve':
        case 'channels.pairing.deny':
          waiting = waiting.filter((one) => one.sender_id !== params.senderId)
          asked.push(`${method.split('.')[2]} ${params.senderId}`)
      }
      return {}
    })
    show(<ChannelsPane />)
    await screen.findAllByRole('button', { name: 'Pair' })
    return asked
  }

  it.each(
    GAPS.flatMap((gap) => [['Pair', 'approve', gap] as const, ['Deny', 'deny', gap] as const]),
  )(
    'two clicks on %s (%s), %i ms apart, answer only the first person',
    async (name, method, gap) => {
      const hand = pressClock()
      const asked = await openPane()
      hand.pause()
      fireEvent.click(first(name))
      await settled(name, 1)
      hand.pass(gap)
      fireEvent.click(first(name))
      await act(async () => {})
      expect(asked).toEqual([`${method} one`])
      hand.pause()
      fireEvent.click(first(name))
      await waitFor(() => expect(asked).toEqual([`${method} one`, `${method} two`]))
    },
  )

  it.each(GAPS)('nor does a second Enter after %i ms, wherever the focus is', async (gap) => {
    const hand = pressClock()
    const asked = await openPane()
    const user = userEvent.setup()
    hand.pause()
    for (let i = 0; i < 80 && document.activeElement !== first('Pair'); i++) await user.tab()
    await user.keyboard('{Enter}')
    await settled('Pair', 1)
    hand.pass(gap)
    first('Pair').focus()
    await user.keyboard('{Enter}')
    expect(asked).toEqual(['approve one'])
    hand.pause()
    await user.tab({ shift: true })
    await user.tab()
    expect(first('Pair')).toHaveFocus()
    await user.keyboard('{Enter}')
    await waitFor(() => expect(asked).toEqual(['approve one', 'approve two']))
  })
})

it.each(GAPS)('two clicks on Install, %i ms apart, do not install a blocked skill', (gap) => {
  const forced: boolean[] = []
  function Skill() {
    const [blocked, setBlocked] = useState(false)
    return (
      <RegistryDetail
        item={{ name: 'notes', identifier: 'hub/notes', source: 'clawhub' }}
        action={blocked ? 'force' : 'install'}
        busy={false}
        mark={null}
        onInstall={(force) => {
          forced.push(force)
          setBlocked(true)
        }}
      />
    )
  }
  const hand = pressClock()
  show(<Skill />)
  hand.pause()
  fireEvent.click(first(/install/i))
  hand.pass(gap)
  fireEvent.click(first(/install/i))
  expect(forced).toEqual([false])
  hand.pause()
  fireEvent.click(first(/install/i))
  expect(forced).toEqual([false, true])
})
