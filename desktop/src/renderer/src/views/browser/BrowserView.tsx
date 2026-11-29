export interface BrowserViewProps {
  /** The session whose browser is shown; null where no conversation is open. */
  sessionKey: string | null
  /** The Browser tab is the selected tab of an open panel. */
  active: boolean
}

/** The workspace panel's Browser tab. */
export function BrowserView(props: BrowserViewProps) {
  void props
  return null
}
