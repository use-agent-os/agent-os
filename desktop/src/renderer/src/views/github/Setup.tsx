import { Copy } from 'lucide-react'
import type { ReactNode } from 'react'
import { toast } from 'sonner'
import { t as tShared } from '@/i18n'
import '@/i18n/en/webGithub'
import {
  ADD_AGENT,
  APPLY_COMMANDS,
  CONFIG_EXAMPLE,
  GUIDE_URL,
  SIGN_IN,
} from '@/lib/github/setup-example'
import { t } from '~/i18n'
import { IconButton } from '~/views/workspace/parts'
import { Commands, GitHubLink } from './parts'

// GitHub work is off: what it does, and how it is set up. The page has no way
// to save the setup, and says where that is done.

function Step({ title, body, children }: { title: string; body: string; children: ReactNode }) {
  return (
    <li className="ghv-step">
      <h3 className="ghv-step__title">{title}</h3>
      <p className="ghv-muted">{body}</p>
      {children}
    </li>
  )
}

/**
 * Lines to read and fill in, so without a copy button. What follows a `#` is left
 * out of a selection: pasted into zsh, it would be an argument and no comment.
 */
function Lines({ lines }: { lines: readonly string[] }) {
  return (
    <pre className="ghv-code">
      <code>
        {lines.map((line) => {
          const [, command, comment] = /^(.*?)(\s+# .*)?$/.exec(line)!
          return (
            <span key={line} className="ghv-code__line">
              {/* A line may break before an option, never inside its dashes. */}
              {command!.split(/(?<=\s)(--?\w[\w-]*)/).map((part, i) =>
                i % 2 ? (
                  <span key={i} className="ghv-code__option">
                    {part}
                  </span>
                ) : (
                  part
                ),
              )}
              {comment ? <span className="ghv-code__comment">{comment}</span> : null}
              {'\n'}
            </span>
          )
        })}
      </code>
    </pre>
  )
}

function copyConfig() {
  navigator.clipboard.writeText(CONFIG_EXAMPLE).then(
    () => toast.success(t('github.configCopied')),
    () => toast.error(tShared('webGithub.copyFailed')),
  )
}

export function Setup() {
  return (
    <section aria-labelledby="ghv-setup" data-source="off" className="ghv-setup">
      <h2 id="ghv-setup" className="ghv-setup__title">
        {tShared('webGithub.offTitle')}
      </h2>
      <p>{tShared('webGithub.offBody')}</p>
      <p className="ghv-muted">{tShared('webGithub.offSaveNote')}</p>
      <ol className="ghv-steps">
        <Step title={tShared('webGithub.offStep1')} body={tShared('webGithub.offStep1Body')}>
          <Lines lines={SIGN_IN} />
        </Step>
        <Step title={tShared('webGithub.offStep2')} body={tShared('webGithub.offStep2Body')}>
          <Lines lines={ADD_AGENT} />
        </Step>
        <Step title={tShared('webGithub.offStep3')} body={tShared('webGithub.offStep3Body')}>
          <div className="ghv-config">
            <pre className="ghv-code" aria-label={tShared('webGithub.offConfigLabel')}>
              <code>{CONFIG_EXAMPLE}</code>
            </pre>
            <IconButton icon={Copy} label={t('github.copyConfig')} onClick={copyConfig} />
          </div>
        </Step>
        <Step title={tShared('webGithub.offStep4')} body={tShared('webGithub.offStep4Body')}>
          <Commands lines={APPLY_COMMANDS} />
        </Step>
      </ol>
      <p className="ghv-setup__warning">{tShared('webGithub.offPublic')}</p>
      <GitHubLink url={GUIDE_URL} className="ghv-setup__guide">
        {tShared('webGithub.offGuide')}
      </GitHubLink>
    </section>
  )
}
