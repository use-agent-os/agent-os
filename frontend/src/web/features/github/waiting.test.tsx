// How a ticket that waits for the owner is named, worded and linked on Home and
// in the Inbox.
import '@/test/web'
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ticketWhy, waitingGlyph, waitingText } from '@/lib/github/words'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { ticket } from '@/test/web-github'
import { TicketName, ticketLabel, ticketLine, ticketPath } from './waiting'

const waits = (stageReason: string | null, change: WorkTicket['change'] = null) =>
  ticket(7, { stage: 'needs_you', stageReason, change })
const ready = { attempt: 1, state: 'ready' } as const

describe('why a ticket waits', () => {
  it('says that a change is ready in a few words', () => {
    expect(waitingText(waits('change_ready', ready))).toBe('Change ready for review')
    expect(waitingText(waits(null, ready))).toBe('Change ready for review')
  })

  it('says both when an earlier approval of the change came to nothing', () => {
    expect(waitingText(waits('publish_pull_closed', ready))).toBe(
      'Change ready for review · Publishing failed: its pull request is closed',
    )
  })

  it.each(['timed_out', 'reply_thread_locked', 'change_too_large', 'moon_phase', null])(
    'says for %s what the GitHub page says',
    (reason) => {
      expect(waitingText(waits(reason))).toBe(ticketWhy(reason).why)
    },
  )
})

describe('how a ticket that waits looks', () => {
  it.each([
    ['change_ready', ready, 'needs_you'],
    // The decision is open again, so it waits for the owner.
    ['publish_refused', ready, 'needs_you'],
    ['publish_refused', null, 'failed'],
    ['run_failed', null, 'failed'],
    ['reply_rejected', null, 'failed'],
    ['no_change', { attempt: 1, state: 'failed' }, 'failed'],
    // Nothing went wrong here: somebody has to look or to ask.
    ['sender_not_allowed', null, 'needs_you'],
    ['posted_as_other_account', null, 'needs_you'],
    ['moon_phase', null, 'needs_you'],
    [null, null, 'needs_you'],
  ] as const)('after %s with the change %j: %s', (reason, change, glyph) => {
    expect(waitingGlyph(waits(reason, change))).toBe(glyph)
  })
})

describe('where a ticket that waits leads', () => {
  it('to its change only while that one is ready', () => {
    expect(ticketPath(waits('change_ready', ready))).toBe('/github?review=t7')
    for (const state of ['superseded', 'failed', 'discarded', 'approved'] as const) {
      expect(ticketPath(waits('no_change', { attempt: 1, state }))).toBe('/github?ticket=t7')
    }
    expect(ticketPath(waits('run_failed'))).toBe('/github?ticket=t7')
  })

  it('and nowhere else, whatever its id is', () => {
    const odd = { ...waits('run_failed'), ticketId: 't7&review=t8#x' }
    expect(new URL(ticketPath(odd), 'https://console.example').searchParams.toString()).toBe(
      new URLSearchParams({ ticket: 't7&review=t8#x' }).toString(),
    )
  })
})

describe('what a ticket that waits is called', () => {
  it('names the repository and says so when there is no title', () => {
    const one = { ...waits('run_failed'), title: ' ' }
    expect(ticketLabel(one)).toBe('acme/site#7 (no title)')
    expect(render(<TicketName ticket={one} />).container).toHaveTextContent('#7 (no title)')
  })

  it('says why it waits before the repository, which a narrow screen may cut', () => {
    expect(ticketLine(waits('change_ready', ready))).toBe('Change ready for review · acme/site')
  })

  it('marks what hides in the name of the repository', () => {
    const odd = { ...waits('run_failed'), repo: `acme/${String.fromCodePoint(0x202e)}etis` }
    expect(ticketLine(odd)).toBe('The run failed · acme/[U+202E]etis')
    expect(ticketLabel(odd)).toBe('acme/[U+202E]etis#7 Question 7')
  })

  it('lets a title that runs from right to left start and end on its own, beside the number', () => {
    const title = String.fromCodePoint(0x5e9, 0x5dc, 0x5d5, 0x5dd)
    const { container } = render(<TicketName ticket={{ ...waits('run_failed'), title }} />)
    const own = container.querySelector('[dir=auto]')!
    expect(own.textContent).toBe(title)
    expect(own.previousElementSibling).toHaveTextContent('#7')
  })
})
