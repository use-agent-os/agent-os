import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ROUTER_FX_PREF_KEY } from './routerFx'
import { AUTO_SCROLL_BOTTOM_GAP_PX, createSeqGate, createStreamController } from './stream'

// The seq gate is the one pure, timing-independent core of the streaming
// renderer. It is ported verbatim from legacy chat.js
// (_markSessionStreamSeqSeen / _sessionStreamSeq / _setSessionStreamSeq /
// _sessionStreamSeqSeen, ) which _acceptStreamSeq
// drives. The DOM-mutation side of the renderer is
// verified by a live-browser sweep (see the parity matrix), NOT here.

describe('stream seq gate', () => {
  it('accepts strictly increasing seqs and rejects duplicates within the 800 window', () => {
    const gate = createSeqGate()
    expect(gate.accept('s1', 1)).toBe(true)
    expect(gate.accept('s1', 1)).toBe(false) // duplicate
    expect(gate.accept('s1', 2)).toBe(true)
  })

  it('tracks seqs per session independently', () => {
    const gate = createSeqGate()
    expect(gate.accept('s1', 5)).toBe(true)
    expect(gate.accept('s2', 5)).toBe(true) // different session
  })

  it('accepts out-of-order (lower-than-highwater) seqs that have not been seen', () => {
    // Legacy dedupes on a Set membership, not on a monotonic counter: a lower
    // seq that was never seen is still accepted (seen.has check).
    const gate = createSeqGate()
    expect(gate.accept('s1', 10)).toBe(true)
    expect(gate.accept('s1', 3)).toBe(true) // never seen, below high-water → accept
    expect(gate.accept('s1', 3)).toBe(false) // now seen → reject
  })

  it('forgets a session it is told to reset, and only that session', () => {
    // A gateway whose stream for a session started over (restart, buffer it no
    // longer holds) reuses low seqs; after a reset they are new again.
    const gate = createSeqGate()
    expect(gate.accept('s1', 1)).toBe(true)
    expect(gate.accept('s1', 2)).toBe(true)
    expect(gate.accept('s2', 1)).toBe(true)
    gate.reset('s1')
    expect(gate.highWater('s1')).toBe(0)
    expect(gate.accept('s1', 1)).toBe(true)
    expect(gate.accept('s2', 1)).toBe(false)
  })

  it('treats non-finite / non-number seqs and empty keys as pass-through (returns true)', () => {
    // a missing key or a non-finite seq is not gated.
    const gate = createSeqGate()
    expect(gate.accept('', 1)).toBe(true)
    expect(gate.accept('', 1)).toBe(true) // empty key never dedupes
    expect(gate.accept('s1', Number.NaN)).toBe(true)
    expect(gate.accept('s1', Number.POSITIVE_INFINITY)).toBe(true)
  })

  it('prunes seen entries below (high-water - 800) once the window is exceeded so an old seq can re-enter', () => {
    // after the seen set exceeds the 800 window it drops
    // every value below (highWater - 800). A seq that predates that cutoff is
    // pruned, so the same low seq is accepted again (the seen memory is bounded).
    const gate = createSeqGate()
    // Seed a low seq, then push the high-water far past it plus fill the window.
    expect(gate.accept('s1', 1)).toBe(true)
    for (let seq = 1000; seq < 1000 + 800; seq += 1) {
      expect(gate.accept('s1', seq)).toBe(true)
    }
    // seen.size is now > 800; high-water = 1799, cutoff = 999. seq 1 < 999 → pruned.
    // Re-presenting seq 1 is accepted again (it was forgotten).
    expect(gate.accept('s1', 1)).toBe(true)
  })

  it('exposes the high-water sequence per session (parity _sessionStreamSeq)', () => {
    const gate = createSeqGate()
    gate.accept('s1', 4)
    gate.accept('s1', 9)
    gate.accept('s1', 7)
    expect(gate.highWater('s1')).toBe(9) // Math.max of accepted seqs
    expect(gate.highWater('s2')).toBe(0) // untouched session
    gate.sync('s2', 12)
    expect(gate.highWater('s2')).toBe(12) // server-advertised subscribe cursor
  })
})

describe('stream history-reconciliation state', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
  })

  it('suppresses replay scroll writes until the hidden entry barrier opens', () => {
    const thread = document.createElement('div')
    thread.dataset.historyReady = 'false'
    Object.defineProperty(thread, 'scrollHeight', { configurable: true, value: 480 })
    thread.scrollTop = 24
    const controller = createStreamController({ current: thread })

    controller.scrollToBottom()
    expect(thread.scrollTop).toBe(24)

    thread.dataset.historyReady = 'true'
    controller.scrollToBottom()
    expect(thread.scrollTop).toBe(480)
  })

  it('re-hydrates the router visual preference on config refresh', () => {
    localStorage.setItem(ROUTER_FX_PREF_KEY, JSON.stringify({ enabled: true }))
    const controller = createStreamController({ current: document.createElement('div') })
    expect(controller.routerFxPref.enabled).toBe(true)

    localStorage.setItem(ROUTER_FX_PREF_KEY, JSON.stringify({ enabled: false }))
    expect(controller.reloadRouterFxPreference()).toBe(false)
    expect(controller.routerFxPref.enabled).toBe(false)

    localStorage.removeItem(ROUTER_FX_PREF_KEY)
  })

  it('renders the live day separator, stamps raw history text, and tracks the finalized bubble', () => {
    const thread = document.createElement('div')
    document.body.appendChild(thread)
    const stampHistoryElement = vi.fn(
      (row: HTMLElement, _stable: string, role: string, text: string) => {
        row.dataset.historyRole = role
        row.dataset.historyRawText = text
      },
    )
    const controller = createStreamController(
      { current: thread },
      {
        getSessionKey: () => 'agent:main:webchat:test',
        dayKey: () => '2026-07-22',
        dayLabel: () => 'Today',
        stampHistoryElement,
      },
    )

    controller.startStreaming()
    controller.appendDelta('final answer')
    const bubble = controller.getStreamBubble()
    controller.endStreaming()

    expect(thread.querySelector('.chat-day-sep')).toHaveTextContent('Today')
    expect(stampHistoryElement).toHaveBeenCalledWith(bubble, '', 'assistant', 'final answer')
    expect(bubble).toHaveAttribute('data-history-raw-text', 'final answer')
    expect(controller.getPendingFinalizedAssistantBubble()).toBe(bubble)
    expect(controller.isPendingFinalizedAssistantBubble(bubble)).toBe(true)

    controller.clearPendingFinalizedAssistantBubble()
    expect(controller.getPendingFinalizedAssistantBubble()).toBeNull()
    expect(bubble).not.toHaveAttribute('data-pending-finalized-assistant')
    controller.clearViewLocalStreamState('test_cleanup')
  })

  it('reuses the shared live-message grouping cursor without splitting a turn', () => {
    const thread = document.createElement('div')
    document.body.appendChild(thread)
    const headerState = { current: { day: '2026-07-22', role: 'user' } }
    const existingSeparator = document.createElement('div')
    existingSeparator.className = 'chat-day-sep'
    existingSeparator.textContent = 'Today'
    thread.appendChild(existingSeparator)

    const controller = createStreamController(
      { current: thread },
      {
        getSessionKey: () => 'agent:main:webchat:test',
        dayKey: () => '2026-07-22',
        dayLabel: () => 'Today',
        headerState,
      },
    )

    controller.startStreaming()
    controller.appendDelta('first answer')

    expect(thread.querySelectorAll('.chat-day-sep')).toHaveLength(1)
    expect(thread.querySelector('.msg.assistant .msg-header')).not.toBeNull()
    expect(headerState.current.role).toBe('assistant')
    controller.endStreaming()
    controller.clearViewLocalStreamState('test_cleanup')
  })

  it('derives, parks, and restores the current live user anchor by default', () => {
    const thread = document.createElement('div')
    document.body.appendChild(thread)
    const user = document.createElement('div')
    user.className = 'msg user'
    user.dataset.historyRole = 'user'
    user.innerHTML = '<div class="msg-body">question</div>'
    thread.appendChild(user)
    const controller = createStreamController(
      { current: thread },
      {
        getSessionKey: () => 'agent:main:webchat:test',
      },
    )

    controller.startStreaming()
    const bubble = controller.ensureStreamBubble()
    expect(controller.getCurrentSessionLiveUserAnchor()).toBe(user)

    expect(controller.parkCurrentSessionStreamState('session_switch')).toBe(true)
    expect(user.isConnected).toBe(false)
    expect(bubble.isConnected).toBe(false)

    expect(controller.restoreLiveStreamStateForSession('agent:main:webchat:test')).toBe(true)
    expect(user.isConnected).toBe(true)
    expect(bubble.isConnected).toBe(true)
    expect(user.nextElementSibling).toBe(bubble)
    controller.clearViewLocalStreamState('test_cleanup')
  })

  it('discards a parked live view whose turn ended off-screen, so a return starts from history', () => {
    const thread = document.createElement('div')
    document.body.appendChild(thread)
    const controller = createStreamController(
      { current: thread },
      {
        getSessionKey: () => 'agent:main:webchat:test',
      },
    )

    controller.startStreaming()
    const bubble = controller.ensureStreamBubble()
    expect(controller.parkCurrentSessionStreamState('session_switch')).toBe(true)

    // The turn was stopped while the session was off-screen (`task.cancelled`
    // only: no stream frame ever closes it).
    expect(controller.discardParkedStreamState('agent:main:webchat:test')).toBe(true)
    expect(controller.discardParkedStreamState('agent:main:webchat:test')).toBe(false)

    expect(controller.restoreLiveStreamStateForSession('agent:main:webchat:test')).toBe(false)
    expect(controller.isStreaming()).toBe(false)
    expect(bubble.isConnected).toBe(false)
    controller.clearViewLocalStreamState('test_cleanup')
  })
})

describe('tail following', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
  })

  function tailThread(scrollHeight: number, clientHeight: number): HTMLDivElement {
    const thread = document.createElement('div')
    thread.dataset.historyReady = 'true'
    Object.defineProperty(thread, 'scrollHeight', { configurable: true, value: scrollHeight })
    Object.defineProperty(thread, 'clientHeight', { configurable: true, value: clientHeight })
    document.body.appendChild(thread)
    return thread
  }

  it('pauses following once the reader is more than the legacy gap above the tail', () => {
    const thread = tailThread(1000, 400)
    const controller = createStreamController({ current: thread })
    expect(controller.isAutoScrollEnabled()).toBe(true)

    // Max scrollTop is 600; sit exactly at the threshold, then past it.
    thread.scrollTop = 600 - (AUTO_SCROLL_BOTTOM_GAP_PX - 1)
    controller.updateAutoScrollFromThread()
    expect(controller.isAutoScrollEnabled()).toBe(true)

    thread.scrollTop = 600 - (AUTO_SCROLL_BOTTOM_GAP_PX + 1)
    controller.updateAutoScrollFromThread()
    expect(controller.isAutoScrollEnabled()).toBe(false)
  })

  it('re-arms following on demand so a switched-away session does not inherit a paused tail', () => {
    // The regression: `_autoScroll` is controller state and the controller
    // outlives a session switch. A reader who scrolled up in session A used to
    // carry `false` into session B, where it suppressed the reveal-time pin and
    // pushed the history renderer onto its `preserveScroll` branch — so B opened
    // stranded at an offset belonging to a different conversation.
    const thread = tailThread(1000, 400)
    const controller = createStreamController({ current: thread })

    thread.scrollTop = 0
    controller.updateAutoScrollFromThread()
    expect(controller.isAutoScrollEnabled()).toBe(false)

    controller.resetAutoScroll()
    expect(controller.isAutoScrollEnabled()).toBe(true)

    controller.scrollToBottom()
    expect(thread.scrollTop).toBe(1000)
  })

  describe('a wheel tick up inside the follow gap', () => {
    function paused() {
      const thread = tailThread(1000, 400)
      const controller = createStreamController({ current: thread })
      thread.scrollTop = 600
      controller.updateAutoScrollFromThread()
      controller.pauseAutoScrollForWheel(new WheelEvent('wheel', { deltaY: -20 }))
      return { thread, controller }
    }

    it('pauses following at once, and stays paused while the reader moves up', () => {
      const { thread, controller } = paused()
      expect(controller.isAutoScrollEnabled()).toBe(false)
      thread.scrollTop = 580
      controller.updateAutoScrollFromThread()
      expect(controller.isAutoScrollEnabled()).toBe(false)
    })

    it('outlives the scroll event of a pin made just before it', () => {
      const { controller } = paused()
      controller.updateAutoScrollFromThread()
      expect(controller.isAutoScrollEnabled()).toBe(false)
    })

    it('resumes when the reader comes back down, or something returns to the tail', () => {
      const { thread, controller } = paused()
      thread.scrollTop = 560
      controller.updateAutoScrollFromThread()
      thread.scrollTop = 580
      controller.updateAutoScrollFromThread()
      expect(controller.isAutoScrollEnabled()).toBe(true)

      const other = paused().controller
      other.scrollToBottom()
      expect(other.isAutoScrollEnabled()).toBe(true)
    })

    it('ignores a wheel that does not move the transcript up', () => {
      const thread = tailThread(1000, 400)
      const inner = document.createElement('pre')
      thread.appendChild(inner)
      const controller = createStreamController({ current: thread })
      thread.scrollTop = 600
      thread.addEventListener('wheel', (e) => controller.pauseAutoScrollForWheel(e))
      const wheel = (init: WheelEventInit) =>
        inner.dispatchEvent(new WheelEvent('wheel', { bubbles: true, ...init }))

      wheel({ deltaY: 20 })
      wheel({ deltaY: -20, ctrlKey: true })
      // A block with its own scroll takes the wheel until it reaches its top.
      inner.style.overflowY = 'auto'
      inner.scrollTop = 30
      wheel({ deltaY: -20 })
      expect(controller.isAutoScrollEnabled()).toBe(true)
      inner.scrollTop = 0
      wheel({ deltaY: -20 })
      expect(controller.isAutoScrollEnabled()).toBe(false)
    })
  })
})

describe('mid-turn steering in the live view', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
  })

  it('closes the live bubble, shows the steered message, and streams the rest below it', () => {
    const thread = document.createElement('div')
    document.body.appendChild(thread)
    const addMessage = vi.fn((role: string, text: string) => {
      const row = document.createElement('div')
      row.className = `msg ${role}`
      row.textContent = text
      thread.appendChild(row)
      return row
    })
    const stampHistoryElement = vi.fn((row: HTMLElement, stable: string) => {
      if (stable) row.dataset.messageId = stable
    })
    const controller = createStreamController(
      { current: thread },
      { getSessionKey: () => 'agent:main:webchat:test', addMessage, stampHistoryElement },
    )

    controller.startStreaming()
    controller.appendDelta('Looking at the red one.')
    const before = controller.getStreamBubble()
    controller.splitStreamAtSteer('use the blue one', 'u-2')
    controller.appendDelta('Switched to blue.')
    const after = controller.getStreamBubble()

    expect(after).not.toBe(before)
    const rows = Array.from(thread.querySelectorAll('.msg')).map((el) => [
      el.classList.contains('user') ? 'user' : 'assistant',
      (el.querySelector('.msg-body') ?? el).textContent?.trim(),
    ])
    expect(rows).toEqual([
      ['assistant', 'Looking at the red one.'],
      ['user', 'use the blue one'],
      ['assistant', 'Switched to blue.'],
    ])
    expect(before).not.toHaveClass('streaming')
    expect(thread.querySelector('[data-message-id="u-2"]')).not.toBeNull()

    // The done frame carries the whole turn's text: the part above the
    // steered message is not repeated in the last bubble.
    controller.reconcileFinalStreamText('Looking at the red one.Switched to blue. Done.')
    controller.flushPendingTextSegment()
    expect(after?.querySelector('.msg-body')?.textContent?.trim()).toBe('Switched to blue. Done.')
    controller.endStreaming()
    controller.clearViewLocalStreamState('test_cleanup')
  })
})
