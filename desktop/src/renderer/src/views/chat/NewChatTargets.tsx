import { Bot, ChevronDown, Folder, FolderPlus, Settings2 } from 'lucide-react'
import { useCallback, useState } from 'react'
import { projectId, projectName } from '@/views/projects/logic'
import { Menu, MenuHeading, MenuItem, MenuSep } from '~/components/menu/PopMenu'
import { t } from '~/i18n'
import { useAgents, useProjects } from '~/stores/projects'
import { useUi } from '~/stores/ui'
import { agentLabel, findProject, homeProjects, projectAgent } from './home-targets'

/**
 * Under the home's composer: who answers the chat about to start, and the
 * project it is filed in. Both are chips with a menu, the header's project
 * chip grown a sibling. They are there only until the first message: from
 * then on the chat's own header says where it is filed.
 */
export function NewChatTargets({
  agentId,
  project,
  onAgent,
  onProject,
}: {
  agentId: string
  /** The chosen project's id, or '' for none. */
  project: string
  onAgent: (agentId: string) => void
  /** The project (null to file nowhere) and the agent a chat in it starts under. */
  onProject: (project: { id: string; name: string } | null, owner: string) => void
}) {
  const agents = useAgents()
  const { projects } = useProjects()
  const openSettings = useUi((s) => s.openSettings)
  const startCreating = useUi((s) => s.startCreatingProject)
  const [open, setOpen] = useState<'agent' | 'project' | null>(null)
  const close = useCallback(() => setOpen(null), [])

  const offered = homeProjects(projects)
  const current = findProject(projects, project)
  const agentName = agentLabel(agentId, agents)
  // The chat's agent stays listed even when the registry has not answered yet.
  const listed = agents.some((a) => a.id === agentId) ? agents : [{ id: agentId }, ...agents]

  return (
    <div className="chat-home-targets" role="group" aria-label={t('chat.home.targets')}>
      <div className="proj-chip__anchor">
        <button
          type="button"
          className="proj-chip app-no-drag"
          aria-haspopup="menu"
          aria-expanded={open === 'agent'}
          aria-label={`${t('chat.home.agent')}: ${agentName}`}
          title={t('chat.home.agent.title')}
          onClick={() => setOpen((v) => (v === 'agent' ? null : 'agent'))}
        >
          <Bot className="size-3.5" strokeWidth={1.75} aria-hidden />
          <span className="proj-chip__name">{agentName}</span>
          <ChevronDown className="size-3 opacity-60" strokeWidth={2} aria-hidden />
        </button>
        {open === 'agent' ? (
          <Menu onClose={close} label={t('chat.home.agent')} align="start" side="top">
            <MenuHeading>{t('chat.home.agent')}</MenuHeading>
            {listed.map((a) => {
              const id = String(a.id)
              return (
                <MenuItem
                  key={id}
                  role="menuitemradio"
                  checked={id === agentId}
                  label={a.name || id}
                  aside={a.name && a.name.toLowerCase() !== id.toLowerCase() ? id : undefined}
                  onSelect={() => {
                    if (id !== agentId) onAgent(id)
                  }}
                />
              )
            })}
            <MenuSep />
            <MenuItem
              icon={Settings2}
              label={t('chat.home.agent.manage')}
              onSelect={() => openSettings('agents')}
            />
          </Menu>
        ) : null}
      </div>

      <div className="proj-chip__anchor">
        <button
          type="button"
          className="proj-chip app-no-drag"
          data-filed={Boolean(current)}
          aria-haspopup="menu"
          aria-expanded={open === 'project'}
          aria-label={`${t('projects.menu.label')}: ${
            current ? projectName(current) : t('chat.home.project.none')
          }`}
          title={t('chat.home.project.title')}
          onClick={() => setOpen((v) => (v === 'project' ? null : 'project'))}
        >
          {current ? (
            <Folder className="size-3.5" strokeWidth={1.75} aria-hidden />
          ) : (
            <FolderPlus className="size-3.5" strokeWidth={1.75} aria-hidden />
          )}
          <span className="proj-chip__name">
            {current ? projectName(current) : t('chat.home.project.none')}
          </span>
          <ChevronDown className="size-3 opacity-60" strokeWidth={2} aria-hidden />
        </button>
        {open === 'project' ? (
          <Menu onClose={close} label={t('projects.menu.label')} align="start" side="top">
            <MenuHeading>{t('projects.menu.label')}</MenuHeading>
            <MenuItem
              role="menuitemradio"
              checked={!current}
              label={t('chat.home.project.none')}
              onSelect={() => {
                if (current) onProject(null, projectAgent(undefined, agents))
              }}
            />
            {offered.map((p) => {
              const id = projectId(p)
              return (
                <MenuItem
                  key={id}
                  role="menuitemradio"
                  checked={id === project}
                  label={projectName(p)}
                  onSelect={() => {
                    if (id !== project)
                      onProject({ id, name: projectName(p) }, projectAgent(p, agents))
                  }}
                />
              )
            })}
            <MenuSep />
            <MenuItem
              icon={FolderPlus}
              label={t('projects.menu.create')}
              onSelect={startCreating}
            />
          </Menu>
        ) : null}
      </div>
    </div>
  )
}
