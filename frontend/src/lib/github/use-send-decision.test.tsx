// What a decision sends, when it sends nothing, and who hears how it ended. The dialogs
// of both apps draw what this says.
import { act, renderHook, waitFor } from '@testing-library/react'
import { useState } from 'react'
import { toast } from 'sonner'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useOperatorStanding } from '@/lib/operator-standing'
import { FakeRpc } from '@/test/fake-rpc'
import { change, COMMIT, FakeChanges, refused } from '@/test/github-change'
import { providersFor } from '@/test/providers'
import type { Decision } from './use-deciding'
import { MAX_NOTE, useSendDecision, type Confirm } from './use-send-decision'
import { changeHoldText } from './words'

const CLICK = { detail: 1 }
/** What a message of its own starts with. */
const THREAD = '#7'
const SEND = ['work.change.approve', 'work.change.revise', 'work.change.discard']

type Given = Partial<Parameters<typeof useSendDecision>[0]>

function open(decision: Decision, given: Given = {}, { note = '', strict = false } = {}) {
  const work = new FakeChanges(new FakeRpc(), change())
  const about = change()
  const onClose = vi.fn()
  const { wrapper, queryClient } = providersFor(work.rpc)
  const view = renderHook(
    (more: Given) => {
      const [words, setWords] = useState(note)
      const props = { decision, change: about, thread: THREAD, over: false, held: null }
      const page = { connected: true, onClose, note: words, onNote: setWords }
      return {
        ...useSendDecision({ ...props, ...page, ...given, ...more }),
        words,
        setWords,
      }
    },
    { wrapper, initialProps: {}, reactStrictMode: strict },
  )
  return {
    work,
    onClose,
    queryClient,
    now: () => view.result.current,
    hear: view.rerender,
    unmount: view.unmount,
    sent: () => work.rpc.calls.filter(({ method }) => SEND.includes(method)),
    /** *method* answers when this is called: with an error, when there is one. */
    hold: (method: string) => {
      let answer!: (error?: Error) => void
      const come = new Promise<void>((resolve, reject) => {
        answer = (error) => (error ? reject(error) : resolve())
      })
      const real = work.rpc.handlers.get(method)!
      work.rpc.handle(method, async (params: Record<string, unknown>) => {
        await come
        return real(params)
      })
      return async (error?: Error) => act(async () => answer(error))
    },
  }
}

let told: string[] = []
beforeEach(() => {
  told = []
  vi.spyOn(toast, 'error').mockImplementation((text) => told.push(String(text)))
  useOperatorStanding.setState({ known: true, proved: true, via: null, presented: true })
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('what is sent', () => {
  it('names for an approval the commit and the digest that were shown', async () => {
    const dialog = open('approve')
    await act(() => dialog.now().decide(CLICK))
    expect(dialog.sent()).toEqual([
      {
        method: 'work.change.approve',
        params: {
          ticketId: 't7',
          attempt: 1,
          commit: COMMIT,
          approvalDigest: 'd1'.padEnd(64, '0'),
        },
      },
    ])
    expect(dialog.onClose).toHaveBeenCalledTimes(1)
    // What the gateway answered is on the page without another read.
    expect(dialog.queryClient.getQueryData(['github-work', 'changes', 't7'])).toMatchObject({
      state: 'approved',
    })
  })

  it('stays what was shown when the gateway has another version by now', async () => {
    const dialog = open('approve')
    dialog.work.put(change({ attempt: 2, commit: 'e'.repeat(40) }))
    await act(() => dialog.now().decide(CLICK))
    expect(dialog.sent()[0]!.params).toMatchObject({ attempt: 1, commit: COMMIT })
    expect(dialog.now()).toMatchObject({ ended: true, refusal: { over: true } })
    expect(dialog.onClose).not.toHaveBeenCalled()
  })

  it('names the run for the other two, and the words as they were written', async () => {
    const discard = open('discard')
    await act(() => discard.now().decide(CLICK))
    expect(discard.sent()[0]!.params).toEqual({ ticketId: 't7', attempt: 1 })
    const revise = open('revise', {}, { note: ' Name the port.\n' })
    await act(() => revise.now().decide(CLICK))
    expect(revise.sent()[0]!.params).toEqual({
      ticketId: 't7',
      attempt: 1,
      note: ' Name the port.\n',
    })
    expect(revise.now().words).toBe('')
    expect(revise.queryClient.getQueryData(['github-work', 'changes', 't7'])).toMatchObject({
      state: 'superseded',
      approvalDigest: null,
    })
  })

  it('leaves the words that were typed since', async () => {
    const dialog = open('revise', {}, { note: 'Name the port.' })
    const answer = dialog.hold('work.change.revise')
    act(() => void dialog.now().decide(CLICK))
    act(() => dialog.now().setWords('And the host.'))
    await answer()
    expect(dialog.now().words).toBe('And the host.')
  })
})

describe('nothing is sent', () => {
  it.each(['approve', 'revise', 'discard'] as const)(
    'by the second click of a double click: %s',
    async (decision) => {
      const dialog = open(decision, {}, { note: 'Name the port.' })
      await act(() => dialog.now().decide({ detail: 2 }))
      expect(dialog.sent()).toEqual([])
      expect(dialog.now().busy).toBe(false)
      // A key, or a screen reader, which counts no clicks.
      await act(() => dialog.now().decide({ detail: 0 }))
      expect(dialog.sent()).toHaveLength(1)
    },
  )

  it('for a version that is over', async () => {
    const dialog = open('approve', { over: true })
    expect(dialog.now().ended).toBe(true)
    await act(() => dialog.now().decide(CLICK))
    expect(dialog.sent()).toEqual([])
  })

  it('a second time once the gateway said that it is over', async () => {
    const dialog = open('approve')
    dialog.work.rpc.handle('work.change.approve', () => {
      throw refused('work.change_terms_changed')
    })
    await act(() => dialog.now().decide(CLICK))
    await act(() => dialog.now().decide(CLICK))
    expect(dialog.sent()).toHaveLength(1)
  })

  it('while one is on the way, and it is not called over before its answer', async () => {
    const dialog = open('approve')
    const answer = dialog.hold('work.change.approve')
    act(() => void dialog.now().decide(CLICK))
    act(() => void dialog.now().decide(CLICK))
    dialog.hear({ over: true, connected: false })
    expect(dialog.now()).toMatchObject({ busy: true, ended: false, stopped: null })
    expect(dialog.sent()).toHaveLength(1)
    await answer()
  })

  it('by a connection that is not the owner’s', async () => {
    useOperatorStanding.setState({ known: true, proved: false, via: 'unbound' })
    const dialog = open('approve')
    expect(dialog.now()).toMatchObject({ unproved: true, commandRuns: false })
    await act(() => dialog.now().decide(CLICK))
    expect(dialog.sent()).toEqual([])
  })

  it('while the gateway is away, and while changes are held but for a discard', async () => {
    const held = changeHoldText('disabled')
    for (const [decision, given, sent] of [
      ['approve', { connected: false }, 0],
      ['discard', { connected: false }, 0],
      ['approve', { held }, 0],
      ['revise', { held }, 0],
      ['discard', { held }, 1],
    ] as const) {
      const dialog = open(decision, given, { note: 'Name the port.' })
      expect(!!dialog.now().stopped).toBe(!sent)
      await act(() => dialog.now().decide(CLICK))
      expect(dialog.sent(), `${decision} ${Object.keys(given)}`).toHaveLength(sent)
    }
  })

  it('of words that say nothing or are too many, counted as the gateway counts', async () => {
    const dialog = open('revise', {}, { note: ' \n' })
    expect(dialog.now().empty).toBe(true)
    await act(() => dialog.now().decide(CLICK))
    // One character for the gateway, two for JavaScript.
    act(() => dialog.now().setWords('😀'.repeat(MAX_NOTE + 1)))
    expect(dialog.now()).toMatchObject({ length: MAX_NOTE + 1, tooLong: true })
    await act(() => dialog.now().decide(CLICK))
    expect(dialog.sent()).toEqual([])
    act(() => dialog.now().setWords('😀'.repeat(MAX_NOTE)))
    expect(dialog.now()).toMatchObject({ length: MAX_NOTE, tooLong: false })
  })
})

describe('how it ended', () => {
  const gone = () => new Error('Connection closed')
  const SAID =
    'The gateway did not confirm it: Connection closed. Look at the change before you try again.'

  it('is said in the dialog while that is open', async () => {
    const dialog = open('approve', {}, { strict: true })
    const answer = dialog.hold('work.change.approve')
    act(() => void dialog.now().decide(CLICK))
    await answer(gone())
    expect(dialog.now()).toMatchObject({ busy: false, ended: false, refusal: { text: SAID } })
    expect(told).toEqual([])
    expect(dialog.onClose).not.toHaveBeenCalled()
  })

  it.each([
    ['left', (dialog: ReturnType<typeof open>) => act(() => dialog.now().leave())],
    ['taken off the screen', (dialog: ReturnType<typeof open>) => dialog.unmount()],
  ])('is said outside of a dialog that was %s', async (_name, away) => {
    const dialog = open('approve')
    const answer = dialog.hold('work.change.approve')
    act(() => void dialog.now().decide(CLICK))
    away(dialog)
    const closed = dialog.onClose.mock.calls.length
    await answer(gone())
    // It says which ticket: the page may be about another one.
    await waitFor(() => expect(told).toEqual([`${THREAD}: ${SAID}`]))
    // It does not close what is open by now.
    expect(dialog.onClose).toHaveBeenCalledTimes(closed)
  })

  it('is said to somebody who left and has no proof', async () => {
    const dialog = open('approve')
    const answer = dialog.hold('work.change.approve')
    act(() => void dialog.now().decide(CLICK))
    dialog.unmount()
    await answer(refused('work.operator_required', { via: 'unbound' }))
    await waitFor(() =>
      expect(told).toEqual([
        '#7: Nothing was decided: the gateway could not tell this connection from an agent’s.',
      ]),
    )
  })

  it.each([
    ['left', (dialog: ReturnType<typeof open>) => act(() => dialog.now().leave())],
    ['taken off the screen', (dialog: ReturnType<typeof open>) => dialog.unmount()],
  ])('needs no word when it went through, in a dialog that was %s', async (_name, away) => {
    const dialog = open('approve')
    const answer = dialog.hold('work.change.approve')
    act(() => void dialog.now().decide(CLICK))
    away(dialog)
    const closed = dialog.onClose.mock.calls.length
    await answer()
    await waitFor(() => expect(dialog.work.versions[0]!.state).toBe('approved'))
    await act(async () => {})
    expect(told).toEqual([])
    // Another dialog may be open by now, and stays.
    expect(dialog.onClose).toHaveBeenCalledTimes(closed)
  })

  it('is not foretold when the proof is lost while the request is out', async () => {
    const dialog = open('approve')
    const answer = dialog.hold('work.change.approve')
    act(() => void dialog.now().decide(CLICK))
    act(() => useOperatorStanding.setState({ proved: false, via: 'window' }))
    // It may still go through: not a word about what was not decided.
    expect(dialog.now()).toMatchObject({ busy: true, unproved: false, commandRuns: false })
    await answer(gone())
    expect(dialog.now()).toMatchObject({
      unproved: true,
      commandRuns: true,
      refusal: { unsure: true, text: SAID },
    })
  })

  it('is not mixed up with how the try before it ended', async () => {
    const dialog = open('approve')
    let answer = dialog.hold('work.change.approve')
    act(() => void dialog.now().decide(CLICK))
    await answer(gone())
    expect(dialog.now().refusal).not.toBeNull()
    answer = dialog.hold('work.change.approve')
    act(() => void dialog.now().decide(CLICK))
    expect(dialog.now()).toMatchObject({ busy: true, refusal: null })
    await answer()
  })

  describe('once a try had no answer', () => {
    const NEVER = /nothing was (decided|sent|signed)|not sent/i
    const LATER =
      'This try was not taken. An earlier one was never confirmed and may have gone through: look at the change before you go on.'
    /** The approval went through, and its answer was lost. */
    async function lost(given: Given = {}) {
      const dialog = open('approve', given)
      const real = dialog.work.rpc.handlers.get('work.change.approve')!
      dialog.work.rpc.handle('work.change.approve', async (params: Record<string, unknown>) => {
        await real(params)
        throw gone()
      })
      await act(() => dialog.now().decide(CLICK))
      expect(dialog.now()).toMatchObject({ unsure: true, refusal: { unsure: true, text: SAID } })
      dialog.work.rpc.handle('work.change.approve', real)
      return dialog
    }

    it.each<[string, () => Error, object]>([
      [
        'the proof',
        () => refused('work.operator_required', { via: 'unbound' }),
        { unproved: true },
      ],
      ['the state', () => refused('work.change_not_ready', { state: 'approved' }), { ended: true }],
      ['the terms', () => refused('work.change_terms_changed'), { ended: true }],
      ['a hold', () => refused('work.change_held', { reason: 'disabled' }), {}],
      ['the ticket', () => refused('work.not_found'), { ended: true }],
    ])('no refusal takes that back: %s', async (_name, error, state) => {
      const dialog = await lost()
      dialog.work.rpc.handle('work.change.approve', () => {
        throw error()
      })
      await act(() => dialog.now().decide(CLICK))
      expect(dialog.now()).toMatchObject({ unsure: true, refusal: { text: LATER }, ...state })
    })

    it('neither does what the page hears since, nor another try without an answer', async () => {
      const dialog = await lost()
      dialog.hear({ held: changeHoldText('disabled') })
      expect(dialog.now().stopped).toMatch(/^Held: /)
      expect(dialog.now().stopped).not.toMatch(NEVER)
      dialog.hear({ over: true })
      expect(dialog.now()).toMatchObject({ ended: true, unsure: true, refusal: { text: SAID } })
      dialog.hear({ over: false })
      dialog.work.rpc.handle('work.change.approve', () => {
        throw gone()
      })
      await act(() => dialog.now().decide(CLICK))
      expect(dialog.now()).toMatchObject({ unsure: true, refusal: { text: SAID } })
    })

    it('nor a second try that was not confirmed, or that was left', async () => {
      let asked = 0
      const confirm = vi.fn<Confirm>(async (_method, terms) => {
        if (++asked === 1) return terms
        throw new Error('Nothing was sent.')
      })
      const dialog = await lost({ confirm })
      await act(() => dialog.now().decide(CLICK))
      expect(dialog.now()).toMatchObject({ unsure: true, refusal: { text: LATER } })

      const other = await lost()
      const answer = other.hold('work.change.approve')
      act(() => void other.now().decide(CLICK))
      other.unmount()
      await answer(refused('work.operator_required', { via: 'unbound' }))
      await waitFor(() => expect(told).toEqual([`#7: ${LATER}`]))
    })

    it.each<[string, () => Error]>([
      ['by a hold', () => refused('work.change_held', { reason: 'disabled' })],
      ['by its signature', () => refused('device.signature_invalid')],
      ['by the closed socket', () => new Error('Not connected')],
    ])(
      'is not said of a try that was turned away %s, nor of the next one',
      async (_name, error) => {
        const dialog = open('approve')
        dialog.work.rpc.handle('work.change.approve', () => {
          throw error()
        })
        for (let tries = 0; tries < 2; tries++) {
          await act(() => dialog.now().decide(CLICK))
          expect(dialog.now().unsure).toBe(false)
          expect(dialog.now().refusal!.text).toMatch(/^Nothing was decided/)
        }
      },
    )
  })

  it('has the page read why changes are held, when the gateway refused for it', async () => {
    const dialog = open('approve')
    dialog.queryClient.setQueryData(['github-work', 'status'], dialog.work.status)
    const old = () => dialog.queryClient.getQueryState(['github-work', 'status'])!.isInvalidated
    dialog.work.rpc.handle('work.change.approve', () => {
      throw refused('work.change_held', { reason: 'git_not_found' })
    })
    expect(old()).toBe(false)
    await act(() => dialog.now().decide(CLICK))
    expect(old()).toBe(true)
    expect(dialog.now().refusal!.text).toMatch(/^Nothing was decided, as changes are held/)
  })

  it('of a discard is on the page without another read', async () => {
    const dialog = open('discard')
    await act(() => dialog.now().decide(CLICK))
    expect(dialog.queryClient.getQueryData(['github-work', 'changes', 't7'])).toMatchObject({
      state: 'discarded',
    })
  })

  it('leaves a version that did not wait as it is, when another one is asked for', async () => {
    const failed = change({ state: 'failed', approvalDigest: null })
    const dialog = open('revise', { change: failed }, { note: 'Name the port.' })
    Object.assign(dialog.work.versions[0]!, failed)
    await act(() => dialog.now().decide(CLICK))
    expect(dialog.sent()).toHaveLength(1)
    expect(dialog.now().refusal).toBeNull()
    expect(dialog.queryClient.getQueryData(['github-work', 'changes', 't7'])).toBeUndefined()
  })

  it('asks for the proof when the gateway does, and says when to wait', async () => {
    for (const via of ['unbound', 'window']) {
      const dialog = open('approve')
      dialog.work.rpc.handle('work.change.approve', () => {
        throw refused('work.operator_required', { via })
      })
      await act(() => dialog.now().decide(CLICK))
      expect(dialog.now()).toMatchObject({
        unproved: true,
        commandRuns: via === 'window',
        refusal: null,
      })
    }
  })

  it('is waited for ten seconds, then the dialog can be left', () => {
    vi.useFakeTimers()
    const dialog = open('approve')
    dialog.hold('work.change.approve')
    act(() => void dialog.now().decide(CLICK))
    act(() => void vi.advanceTimersByTime(9_900))
    expect(dialog.now()).toMatchObject({ busy: true, slow: false })
    act(() => void vi.advanceTimersByTime(200))
    expect(dialog.now()).toMatchObject({ busy: true, slow: true })
  })
})

describe('an app that asks the owner before it sends', () => {
  const SIGNED = { signed: { params: 'terms' } }

  /** An approval that was pressed and waits for the owner. */
  function ask(given: Given = {}) {
    let answer!: (sent: Record<string, unknown>) => void
    let refuse!: (error: Error) => void
    const confirm = vi.fn<Confirm>(
      () =>
        new Promise((resolve, reject) => {
          answer = resolve
          refuse = reject
        }),
    )
    const dialog = open('approve', { confirm, ...given })
    const params: unknown[] = []
    dialog.work.rpc.handle('work.change.approve', (sent: Record<string, unknown>) => {
      params.push(sent)
      return dialog.work.approve({ ...dialog.work.versions[0], ticketId: 't7' })
    })
    act(() => void dialog.now().decide(CLICK))
    return {
      ...dialog,
      confirm,
      params,
      yes: () => act(async () => answer(SIGNED)),
      no: (error: Error) => act(async () => refuse(error)),
      wanted: () => confirm.mock.calls[0]![2](),
    }
  }
  const NOT_SENT =
    'Nothing was sent: the question was closed, replaced or cut off before it was confirmed.'

  it('asks for exactly what was shown, and sends what that answers', async () => {
    const dialog = ask()
    expect(dialog.confirm.mock.calls[0]!.slice(0, 2)).toEqual([
      'work.change.approve',
      { ticketId: 't7', attempt: 1, commit: COMMIT, approvalDigest: 'd1'.padEnd(64, '0') },
    ])
    expect(dialog.now()).toMatchObject({ busy: true, asking: true })
    expect(dialog.params).toEqual([])
    await dialog.yes()
    expect(dialog.params).toEqual([SIGNED])
    expect(dialog.onClose).toHaveBeenCalledTimes(1)
  })

  it('asks for nothing before the other two', async () => {
    const confirm = vi.fn<Confirm>()
    for (const decision of ['revise', 'discard'] as const) {
      const dialog = open(decision, { confirm }, { note: 'Name the port.' })
      await act(() => dialog.now().decide(CLICK))
      expect(dialog.sent()).toHaveLength(1)
    }
    expect(confirm).not.toHaveBeenCalled()
  })

  it('says in the words of the app why nothing was sent, and can be tried again', async () => {
    const dialog = ask()
    await dialog.no(new Error('That took too long. Nothing was sent.'))
    expect(dialog.now()).toMatchObject({ busy: false, asking: false, ended: false })
    expect(dialog.now().refusal).toEqual({ text: 'That took too long. Nothing was sent.' })
    act(() => void dialog.now().decide(CLICK))
    await dialog.yes()
    expect(dialog.params).toEqual([SIGNED])
  })

  it('starts to be patient with the gateway once it was asked', async () => {
    vi.useFakeTimers()
    const dialog = ask()
    act(() => void vi.advanceTimersByTime(60_000))
    expect(dialog.now()).toMatchObject({ asking: true, slow: false })
    dialog.hold('work.change.approve')
    await dialog.yes()
    act(() => void vi.advanceTimersByTime(9_900))
    expect(dialog.now()).toMatchObject({ busy: true, asking: false, slow: false })
    act(() => void vi.advanceTimersByTime(200))
    expect(dialog.now().slow).toBe(true)
  })

  it.each<[string, (dialog: ReturnType<typeof ask>) => void]>([
    ['the version is replaced', (dialog) => dialog.hear({ over: true })],
    ['the connection is lost', (dialog) => dialog.hear({ connected: false })],
    ['changes are held', (dialog) => dialog.hear({ held: changeHoldText('disabled') })],
    [
      'the proof is lost',
      () => act(() => useOperatorStanding.setState({ proved: false, via: 'unbound' })),
    ],
  ])('sends nothing when %s meanwhile, and says so', async (_name, happens) => {
    const dialog = ask()
    expect(dialog.wanted()).toBe(true)
    happens(dialog)
    expect(dialog.wanted()).toBe(false)
    await dialog.yes()
    expect(dialog.params).toEqual([])
    expect(dialog.now().refusal).toEqual({ text: NOT_SENT })
    expect(told).toEqual([])
  })

  it('says that it was not wanted any more, whatever came of asking', async () => {
    const dialog = ask()
    dialog.hear({ over: true })
    await dialog.no(new Error('It was not confirmed. Nothing was sent.'))
    expect(dialog.now().refusal).toEqual({ text: NOT_SENT })
  })

  it('sends nothing once the page is gone, and says so with the ticket', async () => {
    const dialog = ask()
    dialog.unmount()
    expect(dialog.wanted()).toBe(false)
    await dialog.yes()
    expect(dialog.params).toEqual([])
    expect(told).toEqual([`#7: ${NOT_SENT}`])
  })

  it('needs no word when the owner closed it before anything was sent', async () => {
    const dialog = ask()
    act(() => dialog.now().leave())
    await dialog.no(new Error('It was not confirmed. Nothing was sent.'))
    expect(dialog.params).toEqual([])
    expect(told).toEqual([])
  })
})
