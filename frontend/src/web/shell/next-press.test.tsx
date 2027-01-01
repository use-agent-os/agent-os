// A button that comes to the place of the one just pressed, and grants something: the
// press that follows was not meant for it (answer-press.ts). Two people wait to be let
// in, and the second comes to where the first was; "Install" turns into "Install anyway".
import '@/test/web'
import { act, configure, screen, waitFor } from '@testing-library/react'
import userEvent, { type UserEvent } from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { usePairingRequests } from '@/lib/pairing-requests'
import { loadPairingRequests } from '@/lib/pairing-sync'
import { renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { answersReady, HOLD_MS } from '@/lib/answer-press'

// Each page loads its own chunk.
vi.setConfig({ testTimeout: 20_000 })
configure({ asyncUtilTimeout: 5_000 })

// The hand's clock stands still unless a test moves it, so that a slow machine does not
// turn a double press into two.
let now = 0
beforeEach(() => {
  resetShellState()
  usePairingRequests.getState().reset()
  now = 10_000
  vi.spyOn(performance, 'now').mockImplementation(() => now)
  vi.spyOn(Event.prototype, 'timeStamp', 'get').mockImplementation(() => now)
})
afterEach(() => vi.restoreAllMocks())

/** The hand rests until every answer takes a press. */
function pause() {
  answersReady() // Looks where they stand.
  now += HOLD_MS
  expect(answersReady()).toBe(true)
}

/** What a hand finds there now: the first one on the page. */
const first = (name: string) => screen.getAllByRole('button', { name })[0]!

/** Brings the focus there as a hand does. */
async function tabTo(user: UserEvent, name: string) {
  pause()
  if (document.activeElement === first(name)) await user.tab({ shift: true })
  for (let i = 0; i < 80 && document.activeElement !== first(name); i++) await user.tab()
  expect(first(name)).toHaveFocus()
  pause()
}

const GAPS = [120, 200, 300, 420]

/** A channel for which anna and ben wait; who is answered is gone from its list. */
async function openPage(path: string) {
  let waiting = [
    { sender_id: '41', username: 'anna' },
    { sender_id: '42', username: 'ben' },
  ]
  const answer = ({ senderId }: Record<string, unknown>) => {
    waiting = waiting.filter((one) => one.sender_id !== senderId)
    return {}
  }
  const rpc = shellRpc()
    .handle('channels.status', { channels: [{ name: 'team', type: 'telegram' }] })
    .handle('channels.pairing.list', () => ({
      channels: [{ name: 'team', type: 'telegram', pending: waiting, paired: [] }],
    }))
    .handle('channels.pairing.approve', answer)
    .handle('channels.pairing.deny', answer)
  renderShell(path, rpc)
  await act(() => loadPairingRequests(rpc))
  await screen.findAllByRole('button', { name: 'Approve' })
  const asked = (what: string) =>
    rpc.callsTo(`channels.pairing.${what}`).map((params) => params.senderId)
  /** The first is gone, and the answers to the second can be pressed. */
  const second = () =>
    waitFor(() => {
      expect(document.querySelector('main')).not.toHaveTextContent('@anna')
      expect(first('Approve')).toBeEnabled()
    })
  return { user: userEvent.setup(), asked, second }
}

describe.each([
  ['the Inbox', '/inbox'],
  ['Settings › Channels', '/settings/channels'],
])('%s: two people wait to be let in', (_, path) => {
  it.each(GAPS)('two clicks on Approve, %i ms apart, let in only the first', async (gap) => {
    const { user, asked, second } = await openPage(path)
    pause()
    await user.click(first('Approve'))
    await second()
    now += gap
    await user.click(first('Approve'))
    expect(asked('approve')).toEqual(['41'])
    // A press of its own lets the second one in.
    pause()
    await user.click(first('Approve'))
    await waitFor(() => expect(asked('approve')).toEqual(['41', '42']))
  })

  it.each(GAPS)('nor does a second Enter after %i ms, wherever the focus is', async (gap) => {
    const { user, asked, second } = await openPage(path)
    await tabTo(user, 'Approve')
    await user.keyboard('{Enter}')
    await second()
    now += gap
    first('Approve').focus()
    await user.keyboard('{Enter}')
    expect(asked('approve')).toEqual(['41'])
    await tabTo(user, 'Approve')
    await user.keyboard('{Enter}')
    await waitFor(() => expect(asked('approve')).toEqual(['41', '42']))
  })
})

it('Settings › Channels: two clicks on Deny turn away only the first', async () => {
  const { user, asked, second } = await openPage('/settings/channels')
  pause()
  await user.click(first('Deny'))
  await second()
  now += 200
  await user.click(first('Deny'))
  expect(asked('deny')).toEqual(['41'])
})

it.each(GAPS)('two clicks on Install, %i ms apart, do not install a blocked skill', async (gap) => {
  const rpc = shellRpc()
    .handle('skills.list', { skills: [] })
    .handle('skills.search', {
      results: [{ name: 'notes', identifier: 'hub/notes', source: 'clawhub' }],
    })
    .handle('skills.install', { success: false, scan_verdict: 'dangerous', scan_findings: [1] })
  renderShell('/settings/skills', rpc)
  const user = userEvent.setup()
  await user.click(await screen.findByRole('tab', { name: 'Community' }))
  const install = await screen.findByRole('button', { name: 'Install notes' })
  const forced = () => rpc.callsTo('skills.install').map((params) => params.force)
  pause()
  await user.click(install)
  const anyway = await screen.findByRole('button', { name: 'Install notes anyway' })
  await waitFor(() => expect(anyway).toBeEnabled())
  now += gap
  await user.click(anyway)
  expect(forced()).toEqual([false])
  pause()
  await user.click(anyway)
  await waitFor(() => expect(forced()).toEqual([false, true]))
})
