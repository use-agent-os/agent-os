// The gateway's side of `work.change.*` behind the whole web console, as
// `web-github.ts` is for the rest of `work.*`.
import type { WorkChange } from '@/lib/protocol/work_change.generated'
import { FakeChanges as Changes } from './github-change'
import { shellRpc } from './web-shell'

export * from './github-change'

export class FakeChanges extends Changes {
  constructor(...versions: WorkChange[]) {
    super(shellRpc(), ...versions)
  }
}
