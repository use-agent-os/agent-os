// The mark of the menu glides between the items of one menu. The rail and the phone's bar
// are two: when a phone is turned, one goes and the other is there.
import { stubMatchMedia } from '@/test/web'
import { cleanup, screen } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { renderShell, resetShellState } from '@/test/web-shell'
import { PHONE_QUERY } from './use-media-query'

vi.mock('@/web/motion/Mark', () => ({
  Mark: ({ of }: { of: string }) => <i data-testid="mark" data-of={of} />,
}))
beforeEach(resetShellState)

it('has a name of its own in each menu, the same on every item', async () => {
  const names = async (phone: boolean) => {
    stubMatchMedia((q) => phone && q === PHONE_QUERY)
    const found = new Set<string | undefined>()
    for (const path of ['/home', '/inbox', '/usage', '/sessions', '/settings']) {
      renderShell(path)
      found.add((await screen.findByTestId('mark')).dataset.of)
      cleanup()
    }
    return [...found]
  }
  expect(await names(false)).toEqual(['rail'])
  expect(await names(true)).toEqual(['phone-bar'])
})
