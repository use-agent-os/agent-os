import { t } from '@/i18n'
import '@/i18n/en/usage'

// `usage.quota`: the Claude Code and Codex subscription windows the gateway
// recorded from runs it made (nothing is fetched online).

export interface QuotaWindow {
  window: '5h' | 'weekly' | string
  used_pct: number
  /** Epoch seconds, or null when the CLI gave no reset time. */
  resets_at: number | null
  observed_at: number
  source: string
  stale: boolean
}

export interface QuotaAccount {
  harness: string
  account: string
  plan: string | null
  windows: QuotaWindow[]
  observed_at: number | null
  stale: boolean
}

export interface QuotaReport {
  harnesses: Array<{ harness: string; accounts: QuotaAccount[] }>
  now: number
  deferPct: number
}

export const QUOTA_QUERY_KEY = ['usage.quota'] as const

export const HARNESS_LABELS: Record<string, string> = { claude: 'Claude Code', codex: 'Codex' }

export function windowLabel(name: string): string {
  if (name === '5h') return t('usage.quotaWindow5h')
  if (name === 'weekly') return t('usage.quotaWindowWeekly')
  return name
}

/** A compact duration: `2h 05m`, `3d 4h`, `12m`. */
export function formatSpan(seconds: number): string {
  const s = Math.max(0, Math.round(seconds))
  const days = Math.floor(s / 86400)
  const hours = Math.floor((s % 86400) / 3600)
  const minutes = Math.floor((s % 3600) / 60)
  if (days > 0) return `${days}d ${hours}h`
  if (hours > 0) return `${hours}h ${String(minutes).padStart(2, '0')}m`
  return `${minutes}m`
}

/** The bar tone for a share used, against the scheduler's threshold. */
export function quotaTone(usedPct: number, deferPct: number): 'ok' | 'warn' | 'full' {
  const limit = deferPct > 0 ? deferPct : 100
  if (usedPct >= limit) return 'full'
  if (usedPct >= limit * 0.75) return 'warn'
  return 'ok'
}

/** One line under a window's bar: when it resets (or that it already has). */
export function resetText(w: QuotaWindow, now: number): string {
  if (w.resets_at == null) return ''
  if (w.resets_at <= now) return t('usage.quotaReset')
  return t('usage.quotaResetsIn', { when: formatSpan(w.resets_at - now) })
}

/** Accounts with at least one window, harness order kept. */
export function quotaAccounts(report: QuotaReport | undefined): QuotaAccount[] {
  return (report?.harnesses ?? []).flatMap((h) => h.accounts.filter((a) => a.windows.length > 0))
}
