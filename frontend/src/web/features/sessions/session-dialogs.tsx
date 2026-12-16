import { useQueryClient } from '@tanstack/react-query'
import { Loader2 } from 'lucide-react'
import { useId, useState } from 'react'
import { useNavigate } from 'react-router'
import { toast } from 'sonner'
import { useRpc } from '@/app/providers'
import { t } from '@/i18n'
import '@/i18n/en/webPagesWork'
import '@/i18n/en/webSetup'
import { blockedBecause, gate, requireConnection } from '@/lib/disabled-reason'
import { useOperatorStanding } from '@/lib/operator-standing'
import type { RpcState } from '@/lib/ws-rpc'
import { Button } from '@/web/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/web/components/ui/dialog'
import { Input, Select } from '@/web/components/ui/input'
import { AGENTS_QUERY_KEY, createSessionOptimistic } from '@/web/shell/session-data'
import { sessionKeyToPath } from '@/web/shell/session-url'

const NEW_AGENT = '__new__'
const AGENT_ID = /^[a-z0-9_-]+$/

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function errorCode(error: unknown): string {
  return (error as { code?: string } | null)?.code ?? ''
}

// ── New session (can create the agent first) ─────────────────────────────────

export function NewSessionDialog({
  agents,
  connection,
  onClose,
}: {
  agents: { id: string; name: string }[]
  connection: RpcState
  onClose: () => void
}) {
  const rpc = useRpc()
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const [agent, setAgent] = useState(
    agents.some((a) => a.id === 'main') ? 'main' : (agents[0]?.id ?? NEW_AGENT),
  )
  const [newAgentId, setNewAgentId] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const agentSelectId = useId()
  const newAgentFieldId = useId()
  const reasonId = useId()

  const creatingAgent = agent === NEW_AGENT
  const agentId = creatingAgent ? newAgentId.trim().toLowerCase() : agent
  // Creating an agent writes the registry: a console that proved no operator is refused.
  const registryLocked = useOperatorStanding((s) => s.known && !s.proved)
  const startGate = gate(
    requireConnection(connection),
    !agentId ? blockedBecause(t('webPagesWork.newNeedsAgent')) : null,
    creatingAgent && registryLocked ? blockedBecause(t('webSetup.editLockedAgents')) : null,
    creatingAgent && agentId && !AGENT_ID.test(agentId)
      ? blockedBecause(t('webPagesWork.newAgentInvalid'))
      : null,
  )

  const submit = async () => {
    if (startGate.disabled) return
    setBusy(true)
    setError(null)
    let createdAgent = false
    try {
      if (creatingAgent) {
        try {
          await rpc.call('agents.create', { id: agentId, name: agentId })
          createdAgent = true
        } catch (e) {
          // An agent that already exists is fine: open a session on it.
          if (errorCode(e) !== 'agent.exists') throw e
        }
        void queryClient.invalidateQueries({ queryKey: AGENTS_QUERY_KEY })
      }
      const key = await createSessionOptimistic(rpc, queryClient, {
        agentId,
      })
      toast.success(
        createdAgent
          ? t('webPagesWork.createdWithAgent', { agent: agentId })
          : t('webPagesWork.created'),
      )
      onClose()
      navigate(sessionKeyToPath(key))
    } catch (e) {
      const code = errorCode(e)
      if (code === 'UNAUTHORIZED' && creatingAgent) setError(t('webPagesWork.createUnauthorized'))
      else if (code === 'agent.not_found')
        setError(t('webPagesWork.createAgentMissing', { agent: agentId }))
      else setError(t('webPagesWork.createFailed', { message: errorMessage(e) }))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && !busy && onClose()}>
      <DialogContent>
        <form
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault()
            void submit()
          }}
        >
          <DialogHeader>
            <DialogTitle>{t('webPagesWork.newTitle')}</DialogTitle>
            <DialogDescription>{t('webPagesWork.newBody')}</DialogDescription>
          </DialogHeader>
          <div className="flex flex-col gap-1.5">
            <label htmlFor={agentSelectId} className="text-label">
              {t('webPagesWork.colAgent')}
            </label>
            <Select id={agentSelectId} value={agent} onChange={(e) => setAgent(e.target.value)}>
              {agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name}
                </option>
              ))}
              <option value={NEW_AGENT}>{t('webPagesWork.newAgentOption')}</option>
            </Select>
          </div>
          {creatingAgent ? (
            <div className="flex flex-col gap-1.5">
              <label htmlFor={newAgentFieldId} className="text-label">
                {t('webPagesWork.newAgentId')}
              </label>
              <Input
                id={newAgentFieldId}
                autoFocus
                className="font-mono"
                value={newAgentId}
                placeholder={t('webPagesWork.newAgentPlaceholder')}
                onChange={(e) => setNewAgentId(e.target.value)}
              />
              <span className="text-small text-text-muted">{t('webPagesWork.newAgentHint')}</span>
            </div>
          ) : null}
          {error ? (
            <p
              role="alert"
              className="anim-fade-in rounded-control border border-danger/30 bg-danger/10 px-3 py-2"
            >
              {error}
            </p>
          ) : null}
          <DialogFooter className="items-center">
            {startGate.reason ? (
              <span id={reasonId} className="text-small text-text-muted sm:mr-auto">
                {startGate.reason}
              </span>
            ) : null}
            <Button variant="outline" disabled={busy} onClick={onClose}>
              {t('webPagesWork.cancel')}
            </Button>
            <Button
              type="submit"
              variant="primary"
              disabled={busy || startGate.disabled}
              aria-describedby={startGate.reason ? reasonId : undefined}
            >
              {busy ? <Loader2 className="animate-spin" /> : null}
              {creatingAgent ? t('webPagesWork.newCreateAndStart') : t('webPagesWork.newStart')}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
