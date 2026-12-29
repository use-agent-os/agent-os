// How a ticket that waits for the owner is named on Home and in the Inbox. What is
// said of it is tested where that is decided (`lib/github/waiting.test.ts`).
import '@/test/web'
import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ticket } from '@/test/github-work'
import { TicketName } from './waiting'

const waits = ticket(7, { stage: 'needs_you', stageReason: 'run_failed' })

describe('what a ticket that waits is called', () => {
  it('says so when there is no title', () => {
    const { container } = render(<TicketName ticket={{ ...waits, title: ' ' }} />)
    expect(container).toHaveTextContent('#7 (no title)')
  })

  it('lets a title that runs from right to left start and end on its own, beside the number', () => {
    const title = String.fromCodePoint(0x5e9, 0x5dc, 0x5d5, 0x5dd)
    const { container } = render(<TicketName ticket={{ ...waits, title }} />)
    const own = container.querySelector('[dir=auto]')!
    expect(own.textContent).toBe(title)
    expect(own.previousElementSibling).toHaveTextContent('#7')
  })
})
