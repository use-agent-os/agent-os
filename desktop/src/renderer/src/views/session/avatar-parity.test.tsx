import { render } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import { childAvatars } from '@/lib/session-panel/child-avatars'
import { avatarFor, avatarId } from '@/lib/subagent-avatar'
import {
  AVATAR_GOLDEN,
  AVATAR_GOLDEN_MARKUP,
  avatarDrawing,
  goldenChildren,
  markupDrawing,
  referenceDrawing,
} from '@/test/subagent-avatar-golden'
import { SubagentRow } from './SubagentRow'

// The web console runs the same vectors against its own row
// (frontend/src/web/features/chat/panels/session/avatar-parity.test.tsx): a
// subagent has the same avatar in both.
describe('subagent avatar parity: the desktop app', () => {
  const children = goldenChildren()
  const avatars = childAvatars(children)

  function rows() {
    const { container } = render(
      <MemoryRouter>
        {children.map((child) => (
          <SubagentRow key={child.key} child={child} now={0} avatar={avatars.get(child.key)} />
        ))}
      </MemoryRouter>,
    )
    return [...container.querySelectorAll('svg.sv-avatar')]
  }

  it('draws the golden avatar for each key by itself', () => {
    expect(AVATAR_GOLDEN.map(({ seed }) => avatarId(avatarFor(seed)))).toEqual(
      AVATAR_GOLDEN.map(({ solo }) => solo),
    )
  })

  it('shows each golden child the avatar its place in the list gives it', () => {
    expect(rows().map((svg) => svg.getAttribute('data-avatar'))).toEqual(
      AVATAR_GOLDEN.map(({ listed }) => listed),
    )
  })

  it('draws exactly what the shared generator draws, badge nudge included', () => {
    const drawn = rows()
    expect(drawn.map(avatarDrawing)).toEqual(
      children.map((child) => referenceDrawing(avatars.get(child.key)!)),
    )
    expect(avatarDrawing(drawn[0]!)).toBe(markupDrawing(AVATAR_GOLDEN_MARKUP))
  })

  it('keeps the avatar decorative: hidden from assistive technology, 24 px', () => {
    for (const svg of rows()) {
      expect(svg).toHaveAttribute('aria-hidden', 'true')
      expect(svg).toHaveAttribute('width', '24')
      expect(svg.closest('[aria-hidden="true"]')).not.toBeNull()
    }
  })
})
