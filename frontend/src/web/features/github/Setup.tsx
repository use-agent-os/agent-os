import { Check, Copy } from 'lucide-react'
import { useEffect, useState, type ReactNode } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webGithub'
import { copyWithFallback } from '@/lib/clipboard'
import { Button } from '@/web/components/ui/button'
import { GitHubLink } from './parts'
import { CONFIG_EXAMPLE, GUIDE_URL } from './setup-example'

// GitHub work is off: what it does, and how it is set up. The page has no way
// to save the setup, and says where that is done.

function CopyButton({ text }: { text: string }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  useEffect(() => {
    if (state === 'idle') return
    const timer = window.setTimeout(() => setState('idle'), 2500)
    return () => window.clearTimeout(timer)
  }, [state])
  const copy = () =>
    void copyWithFallback(text).then(
      () => setState('copied'),
      () => setState('failed'),
    )
  return (
    <span className="gh-copy">
      <span role="status" className="gh-copy-note">
        {state === 'failed' ? t('webGithub.copyFailed') : null}
        {state === 'copied' ? <span className="sr-only">{t('webGithub.copied')}</span> : null}
      </span>
      <Button size="sm" variant="outline" onClick={copy}>
        {state === 'copied' ? <Check aria-hidden /> : <Copy aria-hidden />}
        {t('webGithub.copy')}
      </Button>
    </span>
  )
}

function Step({ title, body, children }: { title: string; body: string; children: ReactNode }) {
  return (
    <li className="gh-step">
      <h3 className="gh-step-title">{title}</h3>
      <p className="gh-step-body">{body}</p>
      {children}
    </li>
  )
}

function Commands({ lines }: { lines: readonly string[] }) {
  return (
    <pre tabIndex={0} className="gh-code scroll-contained">
      <code>{lines.join('\n')}</code>
    </pre>
  )
}

export function Setup() {
  return (
    <section aria-labelledby="gh-setup" data-source="off" className="gh-setup">
      <h2 id="gh-setup" className="gh-setup-title">
        {t('webGithub.offTitle')}
      </h2>
      <p className="gh-setup-lead">{t('webGithub.offBody')}</p>
      <p className="gh-setup-note">{t('webGithub.offSaveNote')}</p>
      <ol className="gh-steps">
        <Step title={t('webGithub.offStep1')} body={t('webGithub.offStep1Body')}>
          <Commands lines={['GH_CONFIG_DIR=~/.config/gh/agentos-helper gh auth login']} />
        </Step>
        <Step title={t('webGithub.offStep2')} body={t('webGithub.offStep2Body')}>
          <Commands lines={['agentos agents add helper --skills ""']} />
        </Step>
        <Step title={t('webGithub.offStep3')} body={t('webGithub.offStep3Body')}>
          <div className="gh-config">
            <pre
              tabIndex={0}
              aria-label={t('webGithub.offConfigLabel')}
              className="gh-code scroll-contained"
            >
              <code>{CONFIG_EXAMPLE}</code>
            </pre>
            <CopyButton text={CONFIG_EXAMPLE} />
          </div>
        </Step>
        <Step title={t('webGithub.offStep4')} body={t('webGithub.offStep4Body')}>
          <Commands lines={['agentos config reload', 'agentos gateway restart']} />
        </Step>
      </ol>
      <p className="gh-setup-warning">{t('webGithub.offPublic')}</p>
      <GitHubLink url={GUIDE_URL} className="gh-setup-guide">
        {t('webGithub.offGuide')}
      </GitHubLink>
    </section>
  )
}
