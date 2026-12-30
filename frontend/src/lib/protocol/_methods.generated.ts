// Generated from src/agentos/gateway/contract/methods/: do not edit.
// Regenerate with `uv run python scripts/protocol_schema.py write`.

import type { AcpMethods } from './acp.generated'
import type { ActivityMethods } from './activity.generated'
import type { AgentsMethods } from './agents.generated'
import type { ApprovalsMethods } from './approvals.generated'
import type { BrowserMethods } from './browser.generated'
import type { BuiltinsMethods } from './builtins.generated'
import type { ChannelsMethods } from './channels.generated'
import type { ChatMethods } from './chat.generated'
import type { ChatUnlockMethods } from './chat_unlock.generated'
import type { CheckpointsMethods } from './checkpoints.generated'
import type { CommandsMethods } from './commands.generated'
import type { ConfigMethods } from './config.generated'
import type { CronMethods } from './cron.generated'
import type { DevicesMethods } from './devices.generated'
import type { DiagnosticsMethods } from './diagnostics.generated'
import type { DoctorMethods } from './doctor.generated'
import type { DownloadGrantsMethods } from './download_grants.generated'
import type { EnvMethods } from './env.generated'
import type { FlowsMethods } from './flows.generated'
import type { GatewayMethods } from './gateway.generated'
import type { GoalsMethods } from './goals.generated'
import type { LearningMethods } from './learning.generated'
import type { LogsMethods } from './logs.generated'
import type { McpMethods } from './mcp.generated'
import type { MemoryMethods } from './memory.generated'
import type { ModelsMethods } from './models.generated'
import type { NodesMethods } from './nodes.generated'
import type { OnboardingMethods } from './onboarding.generated'
import type { OperatorMethods } from './operator.generated'
import type { PermissionsMethods } from './permissions.generated'
import type { PluginsMethods } from './plugins.generated'
import type { PushMethods } from './push.generated'
import type { RouterMethods } from './router.generated'
import type { SecretsMethods } from './secrets.generated'
import type { SessionChildrenMethods } from './session_children.generated'
import type { SessionsMethods } from './sessions.generated'
import type { SetupMethods } from './setup.generated'
import type { SetupChannelsMethods } from './setup_channels.generated'
import type { SkillsMethods } from './skills.generated'
import type { SystemMethods } from './system.generated'
import type { TasksMethods } from './tasks.generated'
import type { ToolsMethods } from './tools.generated'
import type { TradingMethods } from './trading.generated'
import type { UpdatesMethods } from './updates.generated'
import type { UsageMethods } from './usage.generated'
import type { WorkMethods } from './work.generated'
import type { WorkChangeMethods } from './work_change.generated'
import type { WorkspaceMethods } from './workspace.generated'

/** Every method that has a spec → its `{ params; result }`. */
export type RpcMethods =
  & AcpMethods
  & ActivityMethods
  & AgentsMethods
  & ApprovalsMethods
  & BrowserMethods
  & BuiltinsMethods
  & ChannelsMethods
  & ChatMethods
  & ChatUnlockMethods
  & CheckpointsMethods
  & CommandsMethods
  & ConfigMethods
  & CronMethods
  & DevicesMethods
  & DiagnosticsMethods
  & DoctorMethods
  & DownloadGrantsMethods
  & EnvMethods
  & FlowsMethods
  & GatewayMethods
  & GoalsMethods
  & LearningMethods
  & LogsMethods
  & McpMethods
  & MemoryMethods
  & ModelsMethods
  & NodesMethods
  & OnboardingMethods
  & OperatorMethods
  & PermissionsMethods
  & PluginsMethods
  & PushMethods
  & RouterMethods
  & SecretsMethods
  & SessionChildrenMethods
  & SessionsMethods
  & SetupMethods
  & SetupChannelsMethods
  & SkillsMethods
  & SystemMethods
  & TasksMethods
  & ToolsMethods
  & TradingMethods
  & UpdatesMethods
  & UsageMethods
  & WorkMethods
  & WorkChangeMethods
  & WorkspaceMethods
