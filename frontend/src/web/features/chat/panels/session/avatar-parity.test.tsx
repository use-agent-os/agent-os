import '@/test/web'
import { render } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import { avatarFor, avatarId } from '@/lib/subagent-avatar'
import {
  AVATAR_GOLDEN,
  AVATAR_GOLDEN_DIGEST,
  AVATAR_GOLDEN_MARKUP,
  avatarDrawing,
  drawingsDigest,
  goldenChildren,
  markupDrawing,
  referenceDrawing,
} from '@/test/subagent-avatar-golden'
import { SubagentRow } from './SubagentRow'

// The desktop app runs the same vectors against its own row
// (desktop/src/renderer/src/views/session/avatar-parity.test.tsx): a subagent
// has the same avatar in both.
describe('subagent avatar parity: the web console', () => {
  const children = goldenChildren()

  function rows() {
    const { container } = render(
      <MemoryRouter>
        {children.map((child) => (
          <SubagentRow key={child.key} child={child} now={0} />
        ))}
      </MemoryRouter>,
    )
    return [...container.querySelectorAll('[data-slot="subagent-avatar"]')]
  }

  it('shows each golden child the avatar its key draws', () => {
    expect(AVATAR_GOLDEN.map(({ seed }) => avatarId(avatarFor(seed)))).toEqual(
      AVATAR_GOLDEN.map(({ id }) => id),
    )
    expect(rows().map((svg) => svg.getAttribute('data-avatar'))).toEqual(
      AVATAR_GOLDEN.map(({ id }) => id),
    )
  })

  // The other client asserts the same three things: the two rows draw the same markup.
  it('draws the golden markup for the same keys, badge transform included', () => {
    const drawn = rows().map(avatarDrawing)
    expect(drawn).toEqual(children.map((child) => referenceDrawing(avatarFor(child.key))))
    expect(drawn[0]).toBe(markupDrawing(AVATAR_GOLDEN_MARKUP))
    expect(drawingsDigest(drawn)).toBe(AVATAR_GOLDEN_DIGEST)
  })
})
