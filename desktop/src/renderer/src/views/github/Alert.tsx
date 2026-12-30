import {
  useEffect,
  useId,
  useRef,
  type KeyboardEvent,
  type MouseEvent,
  type ReactNode,
} from 'react'
import { ModalShell } from '@/components/ModalShell'
import { isSecondClick } from '@/lib/github/logic'

/**
 * The sheet that asks once more before something is sent. It opens on the first control in
 * it, which must not confirm anything, and at its top.
 */
export function Alert({
  title,
  body,
  children,
  actions,
  locked,
  onClose,
}: {
  title: string
  /** What it is about, read out with the title. */
  body: ReactNode
  /** Below that: a field, and what came of the last try. */
  children?: ReactNode
  /** The way out first. */
  actions: ReactNode
  /** It cannot be left now. */
  locked: boolean
  onClose: () => void
}) {
  const titleId = useId()
  const bodyId = useId()
  const buttons = useRef<HTMLDivElement>(null)
  useEffect(() => {
    // In a low window the buttons are below what they are about: that is read first.
    const sheet = buttons.current?.closest('.ghv-alert')
    if (sheet) sheet.scrollTop = 0
  }, [])
  // The button that was pressed can give its place to an explanation. The keyboard
  // stays in the sheet, or Escape and Tab would no longer reach it.
  useEffect(() => {
    if (document.activeElement === document.body) buttons.current?.querySelector('button')?.focus()
  })
  return (
    // The second press of a double click on the page's button lands beside the sheet. It
    // is not meant to close it, nor to take the keyboard out of it. A key that is held
    // down presses nothing again; in a text it makes new lines.
    <div
      className="contents"
      onMouseDownCapture={(event: MouseEvent) => {
        if (!isSecondClick(event)) return
        event.stopPropagation()
        if (!(event.target as Element).closest('.ghv-alert')) event.preventDefault()
      }}
      onKeyDownCapture={(event: KeyboardEvent) => {
        const typing = (event.target as Element).closest('textarea')
        if (event.repeat && event.key === 'Enter' && !typing) event.preventDefault()
      }}
    >
      <ModalShell
        role="alertdialog"
        labelledBy={titleId}
        describedBy={bodyId}
        onClose={onClose}
        dismissible={!locked}
        overlayClassName="ghv-alert__overlay"
        className="ghv-alert"
      >
        <h2 id={titleId} className="ghv-alert__title">
          {title}
        </h2>
        <div id={bodyId} className="ghv-alert__body">
          {body}
        </div>
        {children}
        <div ref={buttons} className="ghv-alert__actions">
          {actions}
        </div>
      </ModalShell>
    </div>
  )
}
