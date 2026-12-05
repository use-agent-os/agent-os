import type { PermissionChoice, PermissionMode } from '@/services/approval-monitor'
import { permissionChoiceOptions } from '@/views/approvals/logic'
import { t } from '@/i18n'
import '@/i18n/en/chat'

export interface PermissionModePillsProps {
  // What this browser's chats were set to; `default` follows the setting.
  choice: PermissionChoice
  // The mode the setting gives (from config.get), '' until it is known.
  inherited: PermissionMode | ''
  // Latched true after a 403 from POST /api/elevated-mode (connection not admitted).
  unavailable: boolean
  onSelect: (choice: PermissionChoice) => void
}

/**
 * The permission-mode control of the composer toolbar: one pill per choice
 * (Default, Ask, Auto, Bypass permissions), the chosen one `is-active`. Bypass
 * permissions carries the design-system danger tone (`tone-danger`); lime
 * stays signal-only.
 */
export function PermissionModePills({
  choice,
  inherited,
  unavailable,
  onSelect,
}: PermissionModePillsProps) {
  return (
    <div
      role="radiogroup"
      aria-label={t('chat.toolbarPermissionMode')}
      className="chat-pill-group"
      style={{ display: 'flex', flexWrap: 'wrap', justifyContent: 'flex-end', gap: 4 }}
    >
      {permissionChoiceOptions(inherited).map((option) => {
        const checked = option.value === choice
        const tone = option.value === 'bypass' ? ' tone-danger' : ''
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={checked}
            aria-disabled={unavailable || undefined}
            className={`chat-pill${tone}${checked ? ' is-active' : ''}${
              unavailable ? ' chat-pill--disabled' : ''
            }`}
            title={unavailable ? t('chat.permissionModeUnavailable') : option.desc}
            onClick={() => onSelect(option.value)}
          >
            {option.label}
          </button>
        )
      })}
    </div>
  )
}
