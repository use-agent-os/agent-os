import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { PermissionModePills } from './PermissionModePills'

const labels = () =>
  screen
    .getAllByRole('radio')
    .map((option) => option.querySelector('.chat-mode-option-label')?.textContent)

describe('PermissionModePills', () => {
  it('offers exactly Default, Ask, Auto and Bypass permissions', () => {
    render(
      <PermissionModePills choice="default" inherited="" unavailable={false} onSelect={vi.fn()} />,
    )
    expect(labels()).toEqual(['Default', 'Ask', 'Auto', 'Bypass permissions'])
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
    const option = screen.getByRole('radio', { name: 'Default (Auto)' })
    expect(option).toBeChecked()
    expect(option).toHaveClass('is-active')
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

  it('writes out what each choice does, not only in a tooltip', () => {
    render(
      <PermissionModePills choice="default" inherited="" unavailable={false} onSelect={vi.fn()} />,
    )
    expect(screen.getByRole('radio', { name: 'Default' })).toHaveAccessibleDescription(
      /Follows the permission mode in Settings/,
    )
    expect(screen.getByRole('radio', { name: 'Ask' })).toHaveAccessibleDescription(
      /before every file change/,
    )
    expect(screen.getByRole('radio', { name: 'Auto' })).toHaveAccessibleDescription(
      /cannot be undone/,
    )
    expect(screen.getByText(/Nothing asks first/)).toBeVisible()
  })

  it('reports the picked choice', () => {
    const onSelect = vi.fn()
    render(
      <PermissionModePills choice="default" inherited="" unavailable={false} onSelect={onSelect} />,
    )
    fireEvent.click(screen.getByRole('radio', { name: 'Ask' }))
    expect(onSelect).toHaveBeenCalledWith('ask')
  })

  it('renders every choice disabled when the mode cannot be changed here', () => {
    render(
      <PermissionModePills choice="default" inherited="" unavailable={true} onSelect={vi.fn()} />,
    )
    for (const option of screen.getAllByRole('radio')) {
      expect(option).toHaveAttribute('aria-disabled', 'true')
      expect(option).toHaveClass('chat-mode-option--disabled')
    }
  })
})
