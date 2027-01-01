import { useQuery } from '@tanstack/react-query'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/usage'
import {
  HARNESS_LABELS,
  QUOTA_QUERY_KEY,
  formatSpan,
  quotaAccounts,
  quotaTone,
  resetText,
  windowLabel,
  type QuotaReport,
} from './quota'

const TONE_CLASS = {
  ok: 'bg-accent',
  warn: 'bg-warn',
  full: 'bg-danger',
} as const

/**
 * The 5-hour and weekly subscription windows of Claude Code and Codex
 * (`usage.quota`): % used, when each resets, and how fresh the reading is.
 * Shared by the web usage page and the desktop jobs panel.
 */
export function QuotaCard({
  pollMs = 60_000,
  className = 'rounded-md border border-border bg-card p-4',
}: {
  pollMs?: number
  /** The look of the card: the web console gives its own. */
  className?: string
}) {
  const rpc = useRpc()
  const query = useQuery({
    queryKey: QUOTA_QUERY_KEY,
    queryFn: async () => {
      await rpc.waitForConnection()
      return rpc.call<QuotaReport>('usage.quota', {})
    },
    refetchInterval: pollMs > 0 ? pollMs : false,
    refetchIntervalInBackground: false,
    retry: false,
  })
  const report = query.data
  const accounts = quotaAccounts(report)
  // The gateway's clock at the reading, so the times agree with its own.
  const now = report?.now ?? 0

  return (
    <section className={className} aria-labelledby="quota-card-title">
      <h2 id="quota-card-title" className="text-sm font-medium">
        {t('usage.quotaTitle')}
      </h2>
      <p className="text-xs text-muted-foreground">{t('usage.quotaHint')}</p>
      {query.isError ? (
        <p className="mt-3 text-xs text-danger">{t('usage.quotaFailed')}</p>
      ) : report && accounts.length === 0 ? (
        <p className="mt-3 text-xs text-muted-foreground">{t('usage.quotaEmpty')}</p>
      ) : (
        <div className="mt-3 grid gap-4 sm:grid-cols-2">
          {accounts.map((account) => (
            <div key={`${account.harness}|${account.account}`} data-testid="quota-account">
              <div className="flex items-baseline justify-between gap-2">
                <span className="font-medium">
                  {HARNESS_LABELS[account.harness] ?? account.harness}
                  {account.plan ? ` · ${account.plan}` : ''}
                </span>
                {account.account !== 'default' ? (
                  <span className="truncate text-xs text-muted-foreground">
                    {t('usage.quotaAccount', { account: account.account })}
                  </span>
                ) : null}
              </div>
              <ul className="mt-2 space-y-2">
                {account.windows.map((w) => {
                  const used = Math.round(w.used_pct)
                  const tone = quotaTone(w.used_pct, report?.deferPct ?? 0)
                  return (
                    <li key={w.window} data-stale={w.stale || undefined}>
                      <div className="flex justify-between text-xs">
                        <span>{windowLabel(w.window)}</span>
                        <span>
                          {w.stale ? `${t('usage.quotaStale')} · ` : ''}
                          {t('usage.quotaUsed', { pct: used })}
                        </span>
                      </div>
                      <div
                        className="mt-1 h-1.5 overflow-hidden rounded-full bg-muted"
                        role="meter"
                        aria-label={windowLabel(w.window)}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={Math.min(100, used)}
                      >
                        <div
                          className={`h-full ${w.stale ? 'bg-muted-foreground' : TONE_CLASS[tone]}`}
                          style={{ width: `${Math.min(100, Math.max(0, w.used_pct))}%` }}
                        />
                      </div>
                      <div className="mt-0.5 flex justify-between text-xs text-muted-foreground">
                        <span>{resetText(w, now)}</span>
                        <span title={w.source}>
                          {t('usage.quotaObserved', { span: formatSpan(now - w.observed_at) })}
                        </span>
                      </div>
                    </li>
                  )
                })}
              </ul>
            </div>
          ))}
        </div>
      )}
      {report ? (
        <p className="mt-3 text-xs text-muted-foreground">
          {report.deferPct > 0
            ? t('usage.quotaDefer', { pct: report.deferPct })
            : t('usage.quotaDeferOff')}
        </p>
      ) : null}
    </section>
  )
}
