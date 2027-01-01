import '@/test/web'
import { screen, within } from '@testing-library/react'
import { beforeEach, describe, expect, it } from 'vitest'
import { renderWeb } from '@/test/render-web'
import { NOW, renderShell, resetShellState, shellRpc } from '@/test/web-shell'
import { runRow } from '@/views/cron/logic'
import { QuotaCard } from './QuotaCard'
import { formatSpan, quotaAccounts, quotaTone, resetText, type QuotaReport } from './quota'

const now = NOW / 1000

function report(deferPct = 90): QuotaReport {
  return {
    now,
    deferPct,
    harnesses: [
      {
        harness: 'claude',
        accounts: [
          {
            harness: 'claude',
            account: 'default',
            plan: null,
            observed_at: now - 120,
            stale: false,
            windows: [
              {
                window: '5h',
                used_pct: 93.4,
                resets_at: now + 2 * 3600 + 300,
                observed_at: now - 120,
                source: 'claude stream-json rate_limit_event',
                stale: false,
              },
              {
                window: 'weekly',
                used_pct: 41,
                resets_at: now - 60,
                observed_at: now - 86400,
                source: 'claude stream-json rate_limit_event',
                stale: true,
              },
            ],
          },
        ],
      },
      { harness: 'codex', accounts: [] },
    ],
  }
}

describe('quota logic', () => {
  it('formats spans, tones and reset lines', () => {
    expect(formatSpan(2 * 3600 + 300)).toBe('2h 05m')
    expect(formatSpan(3 * 86400 + 4 * 3600)).toBe('3d 4h')
    expect(formatSpan(59)).toBe('0m')
    expect(quotaTone(93, 90)).toBe('full')
    expect(quotaTone(70, 90)).toBe('warn')
    expect(quotaTone(10, 90)).toBe('ok')
    expect(quotaTone(95, 0)).toBe('warn')
    const [w5h, weekly] = report().harnesses[0]!.accounts[0]!.windows
    expect(resetText(w5h!, now)).toBe('resets in 2h 05m')
    expect(resetText(weekly!, now)).toBe('reset since this reading')
    expect(quotaAccounts(report()).map((a) => a.harness)).toEqual(['claude'])
  })

  it('shows a run held back for quota as deferred, not failed', () => {
    const row = runRow(
      { status: 'deferred', summary: 'deferred: quota (codex weekly window at 96% used)' },
      () => 'now',
    )
    expect(row.status).toBe('deferred')
    expect(row.statusOk).toBe(true)
    expect(row.reply).toMatch(/^deferred: quota/)
  })
})

describe('Usage page quota card', () => {
  beforeEach(() => resetShellState())

  it('shows each window with % used, reset and staleness', async () => {
    const rpc = shellRpc().handle('usage.quota', report())
    renderShell('/usage', rpc)
    const card = within(await screen.findByRole('region', { name: 'Subscription windows' }))
    expect(await card.findByText('Claude Code')).toBeInTheDocument()
    expect(card.getByText('93% used')).toBeInTheDocument()
    expect(card.getByText('Stale · 41% used')).toBeInTheDocument()
    expect(card.getByText('resets in 2h 05m')).toBeInTheDocument()
    expect(card.getByRole('meter', { name: '5-hour' })).toHaveAttribute('aria-valuenow', '93')
    expect(card.getByText('Scheduled runs wait for the reset at 90% used.')).toBeInTheDocument()
  })

  it('has the look of the page it is in: the desktop app shares it', async () => {
    const region = () => screen.findByRole('region', { name: 'Subscription windows' })
    const { unmount } = renderWeb(<QuotaCard />, {
      rpc: shellRpc().handle('usage.quota', report()),
    })
    expect(await region()).toHaveClass('bg-card', 'border')
    unmount()
    renderShell('/usage', shellRpc().handle('usage.quota', report()))
    expect(await region()).toHaveClass('box')
    expect(await region()).not.toHaveClass('bg-card')
  })

  it('says when nothing was recorded and when deferral is off', async () => {
    const rpc = shellRpc().handle('usage.quota', { harnesses: [], now, deferPct: 0 })
    renderShell('/usage', rpc)
    const card = within(await screen.findByRole('region', { name: 'Subscription windows' }))
    expect(await card.findByText(/No readings yet/)).toBeInTheDocument()
    expect(card.getByText('Scheduled runs never wait for a window.')).toBeInTheDocument()
  })
})
