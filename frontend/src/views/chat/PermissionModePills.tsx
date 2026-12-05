import { useId } from 'react'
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
 * The permission-mode control of the run-modes popover: one row per choice
 * (Default, Ask, Auto, Bypass permissions), each with its label and what it
 * does written out under it, the chosen one `is-active` with a check, as the
 * web console's composer menu shows them. Bypass permissions carries the
 * danger tone (`tone-danger`) on its description and when chosen; lime stays
 * signal-only.
 */
export function PermissionModePills({
  choice,
  inherited,
  unavailable,
  onSelect,
}: PermissionModePillsProps) {
  const idBase = useId()
  return (
    <div role="radiogroup" aria-label={t('chat.toolbarPermissionMode')} className="chat-mode-list">
      {permissionChoiceOptions(inherited).map((option) => {
        const checked = option.value === choice
        const tone = option.value === 'bypass' ? ' tone-danger' : ''
        const labelId = `${idBase}-${option.value}-label`
        const descId = `${idBase}-${option.value}-desc`
        return (
          <button
            key={option.value}
            type="button"
            role="radio"
            aria-checked={checked}
            aria-disabled={unavailable || undefined}
            aria-labelledby={labelId}
            aria-describedby={descId}
            className={`chat-mode-option${tone}${checked ? ' is-active' : ''}${
              unavailable ? ' chat-mode-option--disabled' : ''
            }`}
            title={unavailable ? t('chat.permissionModeUnavailable') : undefined}
            onClick={() => onSelect(option.value)}
          >
            <span className="chat-mode-option-text">
              <span id={labelId} className="chat-mode-option-label">
                {option.label}
              </span>
              <span id={descId} className="chat-mode-option-desc">
                {option.desc}
              </span>
            </span>
            <svg
              className="chat-mode-option-check"
              viewBox="0 0 16 16"
              width="14"
              height="14"
              aria-hidden="true"
            >
              <path
                d="M3.5 8.5l3 3 6-7"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.8"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </button>
        )
      })}
    </div>
  )
}
