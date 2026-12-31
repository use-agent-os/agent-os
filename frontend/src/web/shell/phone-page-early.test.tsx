// After a reload the chat can be there before the chunk of the phone's pages: an
// Escape in between must still close the page, not stop the chat's turn.
import '@/test/web'
import { act, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { stubMatchMedia } from '@/test/web'
import { renderShell, resetShellState } from '@/test/web-shell'
import { PHONE_QUERY } from './use-media-query'

vi.mock('./PhonePages', () => new Promise(() => {}))

const originalMatchMedia = window.matchMedia
beforeEach(resetShellState)
afterEach(() => {
  window.matchMedia = originalMatchMedia
})

it('Escape closes a phone page whose chunk has not arrived, and goes no further', async () => {
  stubMatchMedia((q) => q === PHONE_QUERY)
  const { router } = renderShell('/home')
  await act(() => router.navigate('/home', { state: { phonePage: 'sessions' } }))
  expect(document.querySelector('.phone-page')).toBeNull()
  expect(document.getElementById('main-content')).toHaveAttribute('inert')
  const chat = vi.fn()
  document.addEventListener('keydown', chat)
  await userEvent.keyboard('{Escape}')
  document.removeEventListener('keydown', chat)
  await waitFor(() => expect(router.state.location.state).toBeNull())
  expect(document.getElementById('main-content')).not.toHaveAttribute('inert')
  expect(chat).not.toHaveBeenCalled()
})
