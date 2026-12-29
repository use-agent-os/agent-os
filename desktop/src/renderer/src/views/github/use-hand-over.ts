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
 * was on. It goes on at *target* of the new one then, and stays wherever else it is.
 */
export function useHandOver(target: () => HTMLElement | null | undefined): void {
  const had = useContext(HadKeyboard)
  const latest = useRef(target)
  useEffect(() => {
    if (had.current && document.activeElement === document.body) latest.current()?.focus()
  }, [had])
}
