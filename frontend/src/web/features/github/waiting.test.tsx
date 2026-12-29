// How a ticket that waits for the owner is named, worded and linked on Home and
// in the Inbox.
import '@/test/web'
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import type { WorkTicket } from '@/lib/protocol/work.generated'
import { ticket } from '@/test/web-github'
import { TicketName, ticketLabel, ticketLine, ticketPath } from './waiting'
import { ticketWhy, waitingText } from './words'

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

  it('keeps a title that runs from right to left apart from the thread', () => {
    const title = String.fromCodePoint(0x5e9, 0x5dc, 0x5d5, 0x5dd)
    const { container } = render(<TicketName ticket={{ ...waits('run_failed'), title }} />)
    expect(container.querySelector('bdi')).toHaveTextContent(title)
  })
})
