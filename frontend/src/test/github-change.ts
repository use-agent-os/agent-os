// The gateway's side of `work.change.*` for tests: the same transitions and refusals
// as the real store (`gateway/work_change_store.py`), over plain objects. As
// `github-work.ts`, it loads nothing of the web console.
import type { WorkTicket } from '@/lib/protocol/work.generated'
import type { WorkChange, WorkChangeChecks } from '@/lib/protocol/work_change.generated'
import type { RpcError } from '@/lib/ws-rpc'
import type { FakeRpc } from './fake-rpc'
import { coded, FakeWork, move, status, T0, ticket } from './github-work'

export const COMMIT = 'c'.repeat(40)
export const PATCH = `diff --git a/README.md b/README.md
index 1111111..2222222 100644
--- a/README.md
+++ b/README.md
@@ -1,3 +1,3 @@
 # Site
-The port is 80.
+The port is 8080.
 Have fun.
`

export function checks(extra: Partial<WorkChangeChecks> = {}): WorkChangeChecks {
  return {
    state: 'passed',
    command: ['make', 'test'],
    exitCode: 0,
    durationMs: 12_400,
    output: '12 passed\n',
    outputCut: false,
    startedAt: T0,
    ...extra,
  }
}

/** The change of ticket 7 as its first run leaves it. */
export function change(extra: Partial<WorkChange> = {}): WorkChange {
  const attempt = extra.attempt ?? 1
  return {
    ticketId: 't7',
    attempt,
    latestAttempt: attempt,
    state: 'ready',
    stateReason: null,
    repo: 'acme/site',
    number: 7,
    baseBranch: 'main',
    baseSha: 'a'.repeat(40),
    parentSha: 'a'.repeat(40),
    commit: COMMIT,
    head: { owner: 'helper-bot', repo: null, branch: 'agentos/issue-7-t7' },
    pull: null,
    title: 'Say which port',
    body: 'Requested in #7.\n\nThe README names the port now.',
    reply: 'The README names the port now.',
    commitMessage: 'Say which port\n\nRequested in #7. Written by an AI agent.\n',
    summary: 'The README names the port now.',
    note: null,
    files: [
      { path: 'README.md', oldPath: null, status: 'modified', added: 1, removed: 1, flags: [] },
    ],
    linesAdded: 1,
    linesRemoved: 1,
    checks: checks(),
    approvalDigest: `d${attempt}`.padEnd(64, '0'),
    approvedAt: null,
    pushedAt: null,
    createdAt: T0 + attempt * 1000,
    updatedAt: T0 + attempt * 1000,
    ...extra,
  }
}

export class FakeChanges extends FakeWork {
  /** Every version of ticket 7, the oldest first. */
  versions: WorkChange[] = []
  /** The lines of each file, by its path. */
  patches: Record<string, string> = { 'README.md': PATCH }
  asked: WorkTicket = ticket(7, { stage: 'needs_you', stageReason: 'change_ready' })

  constructor(rpc: FakeRpc, ...versions: WorkChange[]) {
    super(rpc)
    this.status = status({ change: { state: 'ready', reason: null } })
    this.tickets = [this.asked]
    for (const version of versions) this.put(version)
    rpc
      .handle('work.change.get', ({ ticketId }: Record<string, unknown>) => {
        if (ticketId !== 't7') throw coded('work.not_found', 'There is no such ticket')
        return { change: structuredClone(this.versions.at(-1) ?? null) }
      })
      .handle('work.change.diff', ({ attempt, path }: Record<string, unknown>) => {
        const file = this.at(attempt).files.find((one) => one.path === path)
        const text = this.patches[path as string]
        if (!file) throw coded('work.not_found', 'There is no such file')
        if (text === undefined) throw coded('UNAVAILABLE', 'It could not be read')
        return { path, oldPath: file.oldPath, text, totalBytes: text.length }
      })
      .handle('work.change.approve', (params: Record<string, unknown>) => this.approve(params))
      .handle('work.change.revise', (params: Record<string, unknown>) => this.revise(params))
      .handle('work.change.discard', (params: Record<string, unknown>) => this.discard(params))
  }

  /** A run has ended with *version*: what waited before it is replaced. */
  put(version: WorkChange): void {
    const before = this.versions.at(-1)
    if (before?.state === 'ready')
      Object.assign(before, { state: 'superseded', approvalDigest: null })
    this.versions.push(version)
    for (const one of this.versions) one.latestAttempt = version.attempt
    this.asked.change = { attempt: version.attempt, state: version.state }
  }

  private at(attempt: unknown): WorkChange {
    const found = this.versions.find((one) => one.attempt === attempt)
    if (!found) throw coded('work.not_found', 'There is no such change')
    return found
  }

  /** `_refuse_held`: only what would start something. */
  private refuseHeld(row: WorkChange): void {
    const { state, reason } = this.status.change
    const other = row.repo !== this.status.repo ? 'repository_changed' : null
    const why = state === 'ready' ? other : reason
    if (why) throw refused('work.change_held', { reason: why })
  }

  approve({ attempt, commit, approvalDigest }: Record<string, unknown>) {
    const row = this.at(attempt)
    this.refuseHeld(row)
    if (row.state !== 'ready') throw refused('work.change_not_ready', { state: row.state })
    if (row.commit !== commit || row.approvalDigest !== approvalDigest) {
      throw refused('work.change_terms_changed')
    }
    this.close(row, 'approved', { approvedAt: Date.now() })
    move(this.asked, 'replying')
    return { ...this.answer(row), approved: true }
  }

  discard({ attempt }: Record<string, unknown>) {
    const row = this.at(attempt)
    if (row.state === 'discarded') return { ...this.answer(row), discarded: false }
    if (row.state !== 'ready') throw refused('work.change_not_ready', { state: row.state })
    this.close(row, 'discarded')
    move(this.asked, 'answered', { stageReason: 'change_discarded' })
    return { ...this.answer(row), discarded: true }
  }

  revise({ attempt }: Record<string, unknown>) {
    const row = this.at(attempt)
    this.refuseHeld(row)
    const waits = ['needs_you', 'answered'].includes(this.asked.stage)
    const asks = ['ready', 'failed', 'superseded'].includes(row.state)
    if (!waits || !asks || row !== this.versions.at(-1)) {
      throw refused('work.change_not_ready', { state: row.state })
    }
    if (row.state === 'ready') this.close(row, 'superseded')
    move(this.asked, 'queued')
    return { ticket: structuredClone(this.asked) }
  }

  close(row: WorkChange, state: WorkChange['state'], extra: Partial<WorkChange> = {}): void {
    Object.assign(row, { state, approvalDigest: null, updatedAt: row.updatedAt + 1000, ...extra })
    this.asked.change = { attempt: row.attempt, state }
  }

  private answer(row: WorkChange) {
    return { change: structuredClone(row), ticket: structuredClone(this.asked) }
  }
}

/** A refusal with its `details`, as `RpcHandlerError` sends them. */
export function refused(code: string, details: Record<string, unknown> = {}): RpcError {
  return Object.assign(coded(code, `refused: ${code}`), { details })
}
