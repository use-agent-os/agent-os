import { useLayoutEffect, useRef, useState, type ComponentProps, type RefObject } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webSign'
import { useSignPrompt, type SignPrompt } from '@/lib/sign-prompt'
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@/web/components/ui/alert-dialog'
import { Button } from '@/web/components/ui/button'
import { cn } from '@/lib/utils'
import { HOLD_MS } from '@/lib/answer-press'

/**
 * A part of what is signed. When it is longer than its place it scrolls, and is a stop
 * for Tab: without a pointer one reads to its end by key.
 */
function Signed({ className, ...props }: ComponentProps<'div'>) {
  const own = useRef<HTMLDivElement>(null)
  const [long, setLong] = useState(false)
  useLayoutEffect(() => {
    const el = own.current!
    const look = () => setLong(el.scrollHeight > el.clientHeight)
    look()
    if (typeof ResizeObserver === 'undefined') return
    const watch = new ResizeObserver(look)
    watch.observe(el)
    return () => watch.disconnect()
  }, [])
  return (
    <div
      ref={own}
      role="group"
      tabIndex={long ? 0 : undefined}
      className={cn('well overflow-auto px-3 py-2', className)}
      {...props}
    />
  )
}

/**
 * How long a button may stay disabled and still get the focus back. Most writes are
 * answered well within it. After that one reads or looks elsewhere on the page without
 * moving the focus, and it should not turn up under the next key.
 */
const WAIT_MS = 2000

/** Ends what the last `giveBack` still does. The next one and each sheet that opens do that. */
let stop = () => {}

/** Gives the focus back. A button that is disabled while its write ends gets it after that. */
function giveBack(el: HTMLElement) {
  stop()
  if (!el.matches(':disabled')) return focusForNextPress(el)
  const wait = new MutationObserver(() => {
    if (el.matches(':disabled')) return
    stop()
    // Not when it has gone somewhere else in the meantime.
    if (document.activeElement === document.body) focusForNextPress(el)
  })
  wait.observe(el, { attributes: true, attributeFilter: ['disabled'] })
  const end = setTimeout(() => wait.disconnect(), WAIT_MS)
  stop = () => {
    clearTimeout(end)
    wait.disconnect()
  }
}

/**
 * The press that closed the sheet may still be held, or pressed again: on a button that
 * has the focus back it would start the write anew. So Enter and Space do nothing until
 * the hand has paused; a repeat never does, as a system may send the first one late.
 */
function focusForNextPress(el: HTMLElement) {
  el.focus({ preventScroll: true })
  let last = performance.now()
  const look = (e: KeyboardEvent) => {
    if (e.isComposing) return
    const press = e.key === 'Enter' || e.key === ' '
    if (!press || (!e.repeat && e.timeStamp - last >= HOLD_MS)) return stop()
    last = e.timeStamp
    e.preventDefault()
    // From the page only: the rule for answers (answer-press.ts) sees it, on the window too.
    e.stopPropagation()
  }
  window.addEventListener('keydown', look, true)
  stop = () => window.removeEventListener('keydown', look, true)
}

/** What goes away as a whole, and leaves the focus to what had it before. */
const PASSING = '[role="dialog"], [role="alertdialog"], [role="menu"]'

/**
 * What this browser's passkey is about to sign, and the tap that asks it.
 *
 * Everything shown is plain text taken from the params being signed: no
 * Markdown, no HTML, nothing an agent wrote is rendered as anything but
 * characters. The button calls `prompt.confirm` directly, so the passkey
 * prompt opens in the tap's own turn.
 *
 * The sheet opens by itself, perhaps under a key on its way. So it takes the focus
 * itself, and none of its buttons does: that key signs nothing and cancels nothing.
 * `focused`: what had the focus outside the sheet, the latest last. It goes back to the
 * latest, or to the one before a dialog that is gone. When a write takes its own button
 * away it goes nowhere: an older place, such as the field of a chat, would take the next
 * Enter for its own.
 */
export function SignRequestSheet(props: { focused?: RefObject<HTMLElement[]> }) {
  const prompt = useSignPrompt((s) => s.prompt)
  return prompt ? <Sheet prompt={prompt} {...props} /> : null
}

function Sheet({ prompt, focused }: { prompt: SignPrompt; focused?: RefObject<HTMLElement[]> }) {
  const { phase, problem } = prompt
  const sheet = useRef<HTMLDivElement>(null)
  const cancel = useRef<HTMLButtonElement>(null)
  const confirm = useRef<HTMLButtonElement>(null)
  // In the sheet its own rules hold.
  useLayoutEffect(() => stop(), [])
  // While the passkey is asked Confirm is disabled, and a browser takes the focus off it.
  useLayoutEffect(() => {
    if (phase !== 'ready' && document.activeElement === confirm.current) sheet.current?.focus()
  }, [phase])
  return (
    <AlertDialog
      open
      onOpenChange={(open) => {
        if (!open) prompt.cancel()
      }}
    >
      <AlertDialogContent
        ref={sheet}
        data-sign-sheet
        className="outline-none"
        onOpenAutoFocus={() => sheet.current?.focus()}
        onCloseAutoFocus={(event) => {
          event.preventDefault()
          // The next one may be open already, as this runs a moment after closing.
          if (useSignPrompt.getState().prompt) return
          const back = focused?.current
            .filter((el) => el.isConnected || !el.closest(PASSING))
            .at(-1)
          if (back?.isConnected) giveBack(back)
        }}
        onKeyDown={(event) => {
          // Back from the sheet itself is its last button, not the page behind it.
          if (event.key !== 'Tab' || !event.shiftKey || event.target !== sheet.current) return
          event.preventDefault()
          ;(phase === 'ready' ? confirm : cancel).current?.focus()
        }}
      >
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
            <Signed
              data-testid="sign-terms"
              aria-label={t('webSign.termsLabel')}
              className="max-h-[40vh]"
            >
              <ul>
                {prompt.lines.map((line, i) => (
                  <li key={i} className="min-h-4 py-0.5 font-mono break-all whitespace-pre-wrap">
                    {line}
                  </li>
                ))}
              </ul>
            </Signed>
          ) : null}
          {prompt.rows.length === 0 ? (
            prompt.lines ? null : (
              <p className="text-text-muted">{t('webSign.nothing')}</p>
            )
          ) : (
            <>
              {prompt.lines ? <p className="text-text-muted">{t('webSign.exact')}</p> : null}
              <Signed
                data-testid="sign-rows"
                aria-label={t('webSign.rowsLabel')}
                className={prompt.lines ? 'max-h-[16vh]' : 'max-h-[40vh]'}
              >
                <dl>
                  {prompt.rows.map((row, i) => (
                    <div key={`${row.path}:${i}`} className="py-1">
                      <dt className="font-mono text-caption break-all text-text-muted">
                        {row.path}
                      </dt>
                      <dd className="font-mono break-all whitespace-pre-wrap">{row.value}</dd>
                    </div>
                  ))}
                </dl>
              </Signed>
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
          <Button ref={cancel} variant="ghost" onClick={prompt.cancel}>
            {t('webSign.cancel')}
          </Button>
          <Button ref={confirm} disabled={phase !== 'ready'} onClick={prompt.confirm}>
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
