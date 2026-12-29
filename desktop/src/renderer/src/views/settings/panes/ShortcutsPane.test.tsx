import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { FakeRpc } from '@/test/fake-rpc'
import { providersFor } from '@/test/providers'
import { ShortcutsPane } from './ShortcutsPane'

describe('Settings › Shortcuts', () => {
  it('lists the workspace panel, Files and Browser keys in the App group', () => {
    render(<ShortcutsPane />, { wrapper: providersFor(new FakeRpc()).wrapper })
    expect(screen.queryByText(/project brief/i)).not.toBeInTheDocument()
    const combo = (label: string) =>
      screen.getByText(label).closest('.stg-keys__row')!.querySelector('.stg-keys__combo')!
    expect(combo('Show or hide the workspace panel')).toHaveAttribute('aria-label', '⌘ \\')
    expect(combo('Open files')).toHaveAttribute('aria-label', '⌘ ⇧ F')
    expect(combo('Open the browser view')).toHaveAttribute('aria-label', '⌘ ⇧ B')
    const app = screen.getByText('Show or hide the workspace panel').closest('.stg-keys')!
    expect(app).toContainElement(screen.getByText('Open the browser view'))
  })

  it('lists ⌘J, the agent switcher, in the Chat group', () => {
    render(<ShortcutsPane />, { wrapper: providersFor(new FakeRpc()).wrapper })
    const combo = screen.getByText('Switch agent').closest('.stg-keys__row')!
    expect(combo.querySelector('.stg-keys__combo')).toHaveAttribute('aria-label', '⌘ J')
    expect(screen.getByText('Stop the current reply').closest('.stg-keys')).toContainElement(
      screen.getByText('Switch agent'),
    )
  })
})
