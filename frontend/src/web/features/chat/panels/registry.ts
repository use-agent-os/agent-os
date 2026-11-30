import {
  Brain,
  FileText,
  FolderTree,
  Globe,
  ListTree,
  TerminalSquare,
  type LucideIcon,
} from 'lucide-react'
import { lazy, type ComponentType, type LazyExoticComponent } from 'react'
import { t } from '@/i18n'
import '@/i18n/en/webChat'
import '@/i18n/en/webPanel'
import { BROWSER_TOOL_METHODS, FILES_TOOL_METHODS } from '@/lib/gateway-methods'
import type { PanelItemKind, PanelTabKind, PanelToolKind } from './panel-store'

// The panel's tab registry. A tool is a tab the + menu opens: one entry here
// (its icon, label, the gateway methods it needs and its lazily loaded body)
// is all it takes to add one — a terminal or a desktop viewer would be the
// next. Item tabs show one transcript item and are opened from the
// transcript, never from the menu.

/** What a tool's body gets from the panel. */
export interface ToolTabProps {
  sessionKey: string
  agentId: string
  /** The tab is the one on screen: a hidden tab stops polling. */
  active: boolean
}

export interface PanelToolDef {
  kind: PanelToolKind
  icon: LucideIcon
  label(): string
  hint(): string
  /** Gateway methods the tool calls first; it is offered only when they are advertised. */
  methods: readonly string[]
  component: LazyExoticComponent<ComponentType<ToolTabProps>>
}

/**
 * The Session tab needs only the session list: a gateway without
 * `sessions.children` or `checkpoints.summary` still lists the subagents
 * from it, and hides the changes.
 */
export const SESSION_TOOL_METHODS: readonly string[] = ['sessions.list']

export const PANEL_TOOLS: readonly PanelToolDef[] = [
  {
    kind: 'files',
    icon: FolderTree,
    label: () => t('webPanel.toolFiles'),
    hint: () => t('webPanel.toolFilesHint'),
    methods: FILES_TOOL_METHODS,
    component: lazy(async () => ({ default: (await import('./files/FilesTab')).FilesTab })),
  },
  {
    kind: 'browser',
    icon: Globe,
    label: () => t('webPanel.toolBrowser'),
    hint: () => t('webPanel.toolBrowserHint'),
    methods: BROWSER_TOOL_METHODS,
    component: lazy(async () => ({ default: (await import('./browser/BrowserTab')).BrowserTab })),
  },
  {
    kind: 'session',
    icon: ListTree,
    label: () => t('webPanel.toolSession'),
    hint: () => t('webPanel.toolSessionHint'),
    methods: SESSION_TOOL_METHODS,
    component: lazy(async () => ({ default: (await import('./session/SessionTab')).SessionTab })),
  },
]

export interface PanelItemDef {
  icon: LucideIcon
  label(): string
}

export const PANEL_ITEMS: Record<PanelItemKind, PanelItemDef> = {
  'tool-output': { icon: TerminalSquare, label: () => t('webChat.panelToolOutput') },
  artifact: { icon: FileText, label: () => t('webChat.panelArtifact') },
  thinking: { icon: Brain, label: () => t('webChat.panelThinking') },
}

export function toolDef(kind: PanelToolKind): PanelToolDef {
  return PANEL_TOOLS.find((tool) => tool.kind === kind)!
}

/** Icon and label for any tab kind. */
export function tabMeta(kind: PanelTabKind): { icon: LucideIcon; label: string } {
  const tool = PANEL_TOOLS.find((entry) => entry.kind === kind)
  if (tool) return { icon: tool.icon, label: tool.label() }
  const item = PANEL_ITEMS[kind as PanelItemKind]
  return { icon: item.icon, label: item.label() }
}
