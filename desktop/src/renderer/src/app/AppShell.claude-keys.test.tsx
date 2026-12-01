import { act, fireEvent, render } from '@testing-library/react'
import { useEffect } from 'react'
import { MemoryRouter, useLocation } from 'react-router'
import { afterEach, describe, expect, it } from 'vitest'
import { KeyboardShortcutProvider } from '@/components/KeyboardShortcuts'
import { useUi } from '~/stores/ui'
import { useWorkspacePanel } from '~/stores/workspace-panel'
import { adjacentSessionHref, useShellShortcuts } from './AppShell'

// The shell's keys follow the Claude desktop app wherever the action is shared.

const seen = { path: '' }
function Probe() {
  useShellShortcuts()
  const { pathname } = useLocation()
  useEffect(() => {
    seen.path = pathname
  }, [pathname])
  return null
}

function renderShell(entries: string[], index?: number) {
  return render(
    <MemoryRouter initialEntries={entries} initialIndex={index}>
      <KeyboardShortcutProvider>
        <Probe />
      </KeyboardShortcutProvider>
    </MemoryRouter>,
  )
}

function press(init: Parameters<typeof fireEvent.keyDown>[1]) {
  act(() => {
    fireEvent.keyDown(document, { metaKey: true, ...init })
  })
}

/** A stand-in for the sidebar's rendered rows, in display order. */
function mountRows(keys: string[], current?: string) {
  const aside = document.createElement('aside')
  aside.className = 'mac-sidebar'
  for (const key of keys) {
    const a = document.createElement('a')
    a.className = 'mac-session'
    a.setAttribute('href', `#/sessions/${key}`)
    if (key === current) a.setAttribute('aria-current', 'page')
    aside.appendChild(a)
  }
  document.body.appendChild(aside)
  return aside
}

afterEach(() => {
  document.querySelectorAll('.mac-sidebar').forEach((el) => el.remove())
  useUi.setState({ sidebarOpen: true, skillsOpen: false, settingsOpen: false })
  useUi.setState({ searchFocusPending: false })
  useWorkspacePanel.getState().close()
})

describe('Claude-compatible shell keys', () => {
  it('⌘B toggles the sidebar; ⇧⌘S no longer does', () => {
    renderShell(['/sessions'])
    press({ key: 'b', code: 'KeyB' })
    expect(useUi.getState().sidebarOpen).toBe(false)
    press({ key: 'b', code: 'KeyB' })
    expect(useUi.getState().sidebarOpen).toBe(true)

    press({ key: 's', code: 'KeyS', shiftKey: true })
    expect(useUi.getState().sidebarOpen).toBe(true)
    expect(useUi.getState().skillsOpen).toBe(true)
  })

  it('⇧⌘K opens the sidebar and asks for its search field', () => {
    useUi.setState({ sidebarOpen: false })
    renderShell(['/sessions'])
    press({ key: 'k', code: 'KeyK', shiftKey: true })
    expect(useUi.getState().sidebarOpen).toBe(true)
    expect(useUi.getState().searchFocusPending).toBe(true)
    expect(useUi.getState().skillsOpen).toBe(false)
  })

  it('⌘/ opens Settings on Shortcuts', () => {
    renderShell(['/sessions'])
    press({ key: '/', code: 'Slash' })
    expect(useUi.getState().settingsOpen).toBe(true)
    expect(useUi.getState().settingsSection).toBe('shortcuts')
  })

  it('⇧⌘F toggles Files', () => {
    renderShell(['/sessions'])
    press({ key: 'f', code: 'KeyF', shiftKey: true })
    expect(useWorkspacePanel.getState().open).toBe(true)
    expect(useWorkspacePanel.getState().tab).toBe('files')
  })

  it('⌘[ and ⌘] walk history', () => {
    renderShell(['/sessions/a', '/sessions/b'], 1)
    press({ key: '[', code: 'BracketLeft' })
    expect(seen.path).toBe('/sessions/a')
    press({ key: ']', code: 'BracketRight' })
    expect(seen.path).toBe('/sessions/b')
  })

  it('⇧⌘] and ⇧⌘[ move through the sidebar rows', () => {
    mountRows(['a', 'b', 'c'], 'b')
    renderShell(['/sessions/b'])
    press({ key: '}', code: 'BracketRight', shiftKey: true })
    expect(seen.path).toBe('/sessions/c')
    press({ key: '{', code: 'BracketLeft', shiftKey: true })
    expect(seen.path).toBe('/sessions/a')
  })
})

describe('adjacentSessionHref', () => {
  it('stops at the ends and starts from an end with no open row', () => {
    mountRows(['a', 'b'], 'a')
    expect(adjacentSessionHref(-1)).toBeNull()
    expect(adjacentSessionHref(1)).toBe('/sessions/b')
    document.querySelectorAll('.mac-sidebar').forEach((el) => el.remove())
    mountRows(['a', 'b'])
    expect(adjacentSessionHref(1)).toBe('/sessions/a')
    expect(adjacentSessionHref(-1)).toBe('/sessions/b')
  })

  it('is null with no rows', () => {
    expect(adjacentSessionHref(1)).toBeNull()
  })
})
