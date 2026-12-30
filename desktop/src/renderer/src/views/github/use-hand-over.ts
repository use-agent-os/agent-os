import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  useRef,
  type FocusEvent,
  type RefObject,
} from 'react'

/** Whether the keyboard is in the page, its dialog included. */
export const HadKeyboard = createContext<RefObject<boolean>>({ current: false })

/** For the element around every state of the page: notes where the keyboard is. */
export function useNoteKeyboard() {
  const had = useRef(false)
  const handlers = useMemo(
    () => ({
      onFocus: () => {
        had.current = true
      },
      onBlur: (event: FocusEvent) => {
        const left = event.target
        // To another element: if that is in the page, its own focus says so right after.
        if (event.relatedTarget) had.current = false
        // To nothing: it moved away, unless what it was on is gone.
        else
          window.setTimeout(() => {
            if (document.activeElement === document.body && left.isConnected) had.current = false
          }, 0)
      },
    }),
    [],
  )
  return { had, handlers }
}

/**
 * One state of the page takes the place of another, and with it goes what the keyboard
 * was on. It goes on at *box* of the new one then, or at the first *inside* of it, and
 * stays wherever else it is.
 */
export function useHandOver(
  box: RefObject<HTMLElement | null>,
  inside?: string,
  wanted = true,
): void {
  const had = useContext(HadKeyboard)
  useEffect(() => {
    if (!wanted || !had.current || document.activeElement !== document.body) return
    const first = inside ? box.current?.querySelector<HTMLElement>(inside) : null
    ;(first ?? box.current)?.focus()
  }, [had, box, inside, wanted])
}

/**
 * A button that comes and goes with what it is about, such as **Try again**: when it is not
 * *there* any more and the keyboard was on it, the keyboard goes on at *next*.
 */
export function useGoOn(there: boolean, next: () => HTMLElement | null | undefined): void {
  const had = useContext(HadKeyboard)
  const was = useRef(there)
  useEffect(() => {
    const left = was.current && !there
    was.current = there
    if (!left || !had.current || document.activeElement !== document.body) return
    next()?.focus({ preventScroll: true })
  })
}
