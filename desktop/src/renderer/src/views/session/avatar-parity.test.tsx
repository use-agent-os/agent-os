import { render } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import { avatarFor, avatarId } from '@/lib/subagent-avatar'
import { buildSubagentAvatar } from '@/views/chat/transcript/acp'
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

// The web console runs the same vectors against its own row
// (frontend/src/web/features/chat/panels/session/avatar-parity.test.tsx): a
// subagent has the same avatar in both.
describe('subagent avatar parity: the desktop app', () => {
  const children = goldenChildren()

  function rows() {
    const { container } = render(
      <MemoryRouter>
        {children.map((child) => (
          <SubagentRow key={child.key} child={child} now={0} />
        ))}
      </MemoryRouter>,
    )
    return [...container.querySelectorAll('svg.sv-avatar')]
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

  it('draws the transcript card and the row alike: the same tile, the same paths', () => {
    const paths = (svg: Element) =>
      JSON.stringify({ ...JSON.parse(avatarDrawing(svg)), transform: null })
    const drawn = rows()
    children.forEach((child, i) => {
      const plate = buildSubagentAvatar(child.key)
      expect(plate).toHaveAttribute('data-avatar', drawn[i]!.getAttribute('data-avatar'))
      expect(paths(plate.querySelector('svg')!)).toBe(paths(drawn[i]!))
    })
  })

  it('keeps the avatar decorative: hidden from assistive technology, 24 px', () => {
    for (const svg of rows()) {
      expect(svg).toHaveAttribute('aria-hidden', 'true')
      expect(svg).toHaveAttribute('width', '24')
      expect(svg.closest('[aria-hidden="true"]')).not.toBeNull()
    }
  })
})
