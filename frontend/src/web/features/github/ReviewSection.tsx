import { useId, type ReactNode } from 'react'

/** One part of the review page: its name, with what belongs beside it, and the part itself. */
export function Section({
  area,
  title,
  side,
  children,
}: {
  area: 'plan' | 'texts' | 'check' | 'files' | 'decide'
  title: string
  side?: ReactNode
  children: ReactNode
}) {
  const id = useId()
  return (
    <section aria-labelledby={id} data-area={area} className="gr-section">
      <div className="gr-side">
        {/* Where the keyboard goes when what it was on is gone. */}
        <h2 id={id} tabIndex={-1} className="gh-heading">
          {title}
        </h2>
        {side}
      </div>
      <div className="gr-main">{children}</div>
    </section>
  )
}
