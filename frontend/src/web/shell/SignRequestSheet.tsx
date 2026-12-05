import { t } from '@/i18n'
import '@/i18n/en/webSign'
import { useSignPrompt } from '@/lib/sign-prompt'
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/web/components/ui/alert-dialog'
import { Button } from '@/web/components/ui/button'

/**
 * What this browser's passkey is about to sign, and the tap that asks it.
 *
 * Everything shown is plain text taken from the params being signed: no
 * Markdown, no HTML, nothing an agent wrote is rendered as anything but
 * characters. The button calls `prompt.confirm` directly, so the passkey
 * prompt opens in the tap's own turn.
 */
export function SignRequestSheet() {
  const prompt = useSignPrompt((s) => s.prompt)
  if (!prompt) return null
  const { phase, problem } = prompt
  return (
    <AlertDialog
      open
      onOpenChange={(open) => {
        if (!open) prompt.cancel()
      }}
    >
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{t('webSign.title')}</AlertDialogTitle>
          <AlertDialogDescription>{t('webSign.body')}</AlertDialogDescription>
        </AlertDialogHeader>
        <div className="flex min-w-0 flex-col gap-2 text-small">
          <p className="text-text-muted">
            {t('webSign.request')}{' '}
            <span className="font-mono break-all text-text">{prompt.method}</span>
          </p>
          {prompt.lines ? (
            // The terms in words: every address whole, every leg, nothing an
            // agent wrote rendered as anything but characters.
            <ul
              data-testid="sign-terms"
              className="max-h-[40vh] overflow-auto rounded-control border border-border bg-surface-1 px-3 py-2"
            >
              {prompt.lines.map((line, i) => (
                <li key={i} className="min-h-4 py-0.5 font-mono break-all whitespace-pre-wrap">
                  {line}
                </li>
              ))}
            </ul>
          ) : null}
          {prompt.rows.length === 0 ? (
            prompt.lines ? null : (
              <p className="text-text-muted">{t('webSign.nothing')}</p>
            )
          ) : (
            <>
              {prompt.lines ? <p className="text-text-muted">{t('webSign.exact')}</p> : null}
              <dl
                data-testid="sign-rows"
                className={
                  (prompt.lines ? 'max-h-[16vh]' : 'max-h-[40vh]') +
                  ' overflow-auto rounded-control border border-border bg-surface-1 px-3 py-2'
                }
              >
                {prompt.rows.map((row, i) => (
                  <div key={`${row.path}:${i}`} className="py-1">
                    <dt className="font-mono text-caption break-all text-text-muted">{row.path}</dt>
                    <dd className="font-mono break-all whitespace-pre-wrap">{row.value}</dd>
                  </div>
                ))}
              </dl>
            </>
          )}
          {prompt.secrets.length > 0 ? (
            <p className="text-text-muted">
              {t('webSign.secrets', { names: prompt.secrets.join(', ') })}
            </p>
          ) : null}
          {problem ? (
            <p role="alert" className="text-danger">
              {t(problem === 'dismissed' ? 'webSign.dismissed' : 'webSign.failed')}
            </p>
          ) : null}
        </div>
        <AlertDialogFooter>
          <Button variant="ghost" onClick={prompt.cancel}>
            {t('webSign.cancel')}
          </Button>
          <Button disabled={phase !== 'ready'} onClick={prompt.confirm}>
            {phase === 'asking'
              ? t('webSign.asking')
              : phase === 'preparing'
                ? t('webSign.preparing')
                : t('webSign.confirm')}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}
