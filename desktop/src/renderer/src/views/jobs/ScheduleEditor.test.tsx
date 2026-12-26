import { render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ScheduleEditor } from './ScheduleEditor'
import { clockLabel, DEFAULT_NATURAL, type BuilderState } from './logic'

// Thu 10 Sep 2026, 12:00 UTC. A daily 09:00 job then fires next at
// 13:00 UTC the same day in New York (EDT, UTC-4) and at 00:00 UTC the
// next day in Tokyo (UTC+9) — never at 09:00 local unless the preview
// ignores the job timezone.
const NOW = Date.UTC(2026, 8, 10, 12, 0, 0)

const builder: BuilderState = {
  natural: { ...DEFAULT_NATURAL },
  interval: { value: 5, unit: 'minutes' },
  atLocal: '',
}

function editor(tz: string) {
  return (
    <ScheduleEditor
      form={{ scheduleKind: 'cron', cron: '0 9 * * *', every: '', at: '', tz }}
      builder={builder}
      onForm={() => {}}
      onBuilder={() => {}}
    />
  )
}

function previewLabels(): string[] {
  return screen.getAllByRole('listitem').map((li) => li.textContent ?? '')
}

describe('ScheduleEditor next-runs preview', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(NOW)
  })
  afterEach(() => {
    vi.useRealTimers()
  })

  it('previews in the job timezone and follows form.tz when it changes', () => {
    const { rerender } = render(editor('America/New_York'))
    expect(previewLabels()).toEqual([
      clockLabel(new Date(Date.UTC(2026, 8, 10, 13, 0, 0)), NOW),
      clockLabel(new Date(Date.UTC(2026, 8, 11, 13, 0, 0)), NOW),
      clockLabel(new Date(Date.UTC(2026, 8, 12, 13, 0, 0)), NOW),
    ])

    rerender(editor('Asia/Tokyo'))
    expect(previewLabels()).toEqual([
      clockLabel(new Date(Date.UTC(2026, 8, 11, 0, 0, 0)), NOW),
      clockLabel(new Date(Date.UTC(2026, 8, 12, 0, 0, 0)), NOW),
      clockLabel(new Date(Date.UTC(2026, 8, 13, 0, 0, 0)), NOW),
    ])
  })

  it('treats an empty timezone as UTC, as the scheduler does', () => {
    render(editor(''))
    expect(previewLabels()[0]).toBe(clockLabel(new Date(Date.UTC(2026, 8, 11, 9, 0, 0)), NOW))
  })
})
