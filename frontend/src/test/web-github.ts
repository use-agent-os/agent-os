// The gateway's side of `work.*` behind the whole web console: what `github-work.ts`
// answers, over the calls of the console's shell.
import { FakeWork as Work } from './github-work'
import { shellRpc } from './web-shell'

export * from './github-work'

export class FakeWork extends Work {
  constructor() {
    super(shellRpc())
  }
}
