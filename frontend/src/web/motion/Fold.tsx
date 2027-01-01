import * as m from 'motion/react-m'
import { use, useState, type ReactNode } from 'react'
import { Motion } from './Motion'
import { MotionContext, useFrom } from './motion-state'
import { fold } from './presets'

/**
 * A part that opens and closes, whatever its height. What is in it stays drawn, so what
 * was open inside is open again; closed, it is out of reach.
 *
 * `was`: how it stood before it was first drawn, when that is not what `open` says.
 */
export function Fold({
  open,
  was = !open,
  children,
}: {
  open: boolean
  was?: boolean
  children: ReactNode
}) {
  // An element of the library drawn before the features are there takes no change until
  // they are: one opened that early stays a plain one.
  const [plain] = useState(!use(MotionContext).loaded)
  const from = useFrom(was ? 'open' : 'shut')
  if (plain) return <div hidden={!open}>{children}</div>
  return (
    <Motion>
      <m.div variants={fold} initial={from} animate={open ? 'open' : 'shut'}>
        {children}
      </m.div>
    </Motion>
  )
}
