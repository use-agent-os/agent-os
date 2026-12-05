import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { PermissionModePills } from './PermissionModePills'

describe('PermissionModePills', () => {
  it('offers exactly Default, Ask, Auto and Bypass permissions', () => {
    render(
      <PermissionModePills choice="default" inherited="" unavailable={false} onSelect={vi.fn()} />,
    )
    expect(screen.getAllByRole('radio').map((pill) => pill.textContent)).toEqual([
      'Default',
      'Ask',
      'Auto',
      'Bypass permissions',
    ])
    expect(screen.getByRole('radiogroup', { name: 'Permission mode' })).toBeInTheDocument()
  })

  it('names the mode Default follows once the setting is known', () => {
    render(
      <PermissionModePills
        choice="default"
        inherited="auto"
        unavailable={false}
        onSelect={vi.fn()}
      />,
    )
    const pill = screen.getByRole('radio', { name: 'Default (Auto)' })
    expect(pill).toBeChecked()
    expect(pill).toHaveClass('is-active')
  })

  it('marks the chosen mode and gives Bypass permissions the danger tone', () => {
    render(
      <PermissionModePills
        choice="bypass"
        inherited="auto"
        unavailable={false}
        onSelect={vi.fn()}
      />,
    )
    const bypass = screen.getByRole('radio', { name: 'Bypass permissions' })
    expect(bypass).toBeChecked()
    expect(bypass.className).toMatch(/tone-danger/)
    expect(screen.getByRole('radio', { name: 'Auto' })).not.toBeChecked()
    expect(screen.getByRole('radio', { name: 'Auto' }).className).not.toMatch(/tone-danger/)
  })

  it('explains each mode in its tooltip', () => {
    render(
      <PermissionModePills choice="default" inherited="" unavailable={false} onSelect={vi.fn()} />,
    )
    expect(screen.getByRole('radio', { name: 'Ask' })).toHaveAttribute(
      'title',
      expect.stringMatching(/before every file change/),
    )
  })

  it('reports the picked choice', () => {
    const onSelect = vi.fn()
    render(
      <PermissionModePills choice="default" inherited="" unavailable={false} onSelect={onSelect} />,
    )
    fireEvent.click(screen.getByRole('radio', { name: 'Ask' }))
    expect(onSelect).toHaveBeenCalledWith('ask')
  })

  it('renders every pill disabled when the mode cannot be changed here', () => {
    render(
      <PermissionModePills choice="default" inherited="" unavailable={true} onSelect={vi.fn()} />,
    )
    for (const pill of screen.getAllByRole('radio')) {
      expect(pill).toHaveAttribute('aria-disabled', 'true')
      expect(pill).toHaveClass('chat-pill--disabled')
    }
  })
})
