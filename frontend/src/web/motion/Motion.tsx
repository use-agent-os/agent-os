import { LazyMotion, MotionConfig, type FeatureBundle } from 'motion/react'
import { use, type ReactNode } from 'react'
import { MotionContext } from './motion-state'
import { DEFAULT } from './presets'

/** Before they are there: what is drawn stands still, and is all there. */
const NOTHING = {} as FeatureBundle

/**
 * Around the moving elements of a part (`m.*`), inside that part and not around the
 * console: this much of the library is too large for the entry. What it gives them,
 * and whether anything moves, comes from the one MotionProvider.
 */
export function Motion({ children }: { children: ReactNode }) {
  const { loaded } = use(MotionContext)
  return (
    <LazyMotion features={loaded?.features ?? NOTHING} strict>
      <MotionConfig transition={DEFAULT}>{children}</MotionConfig>
    </LazyMotion>
  )
}
