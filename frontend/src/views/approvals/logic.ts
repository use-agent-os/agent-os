// Pure approvals-view helpers ported 1:1 from the legacy view
// (src/agentos/gateway/static/js/views/approvals.js). Each function carries the
// legacy line range it mirrors so the parity matrix stays auditable. The
// pending-list / resolve / poll behaviors live in the Task-1 approval-monitor
// service (services/approval-monitor.ts); this module owns the copy of the
// three permission modes every surface offers (settings, chat, automations).

import {
  normalizeElevatedMode,
  PERMISSION_MODES,
  type Approval,
  type PermissionChoice,
  type PermissionMode,
} from '@/services/approval-monitor'
// Registers this view's copy; it ships in this chunk, not the entry bundle.
import '@/i18n/en/approvals'
import { t } from '@/i18n'

// Re-exported from the single elevated-mode source of truth
// (services/approval-monitor.ts) so existing approvals-view imports of
// `normalizeElevatedMode` from this module keep resolving without a duplicate
// implementation. The chat toolbar shares the same source.
export { normalizeElevatedMode }

// (_approvalDetail) — the pending-card Details body: the
// warning text when present, else the FULL pretty-printed args/params JSON with
// NO length cap. This is deliberately distinct from the modal contract's
// approvalDetail (services/approval-monitor.ts), which truncates at 900 chars
// for the compact prompt; the legacy VIEW rendered args in full.
export function approvalCardDetail(item: Approval): string {
  if (item.warning) return String(item.warning)
  const args = item.args ?? item.params ?? null
  if (!args) return ''
  try {
    return JSON.stringify(args, null, 2)
  } catch {
    return String(args)
  }
}

export interface ModeOption<V extends string = PermissionMode> {
  value: V
  label: string
  desc: string
}

/** The name a permission mode is shown under. */
export function permissionModeLabel(mode: PermissionMode): string {
  if (mode === 'ask') return t('approvals.modeAskLabel')
  if (mode === 'bypass') return t('approvals.modeBypassLabel')
  return t('approvals.modeAutoLabel')
}

/** One plain sentence on what a permission mode does. */
export function permissionModeDesc(mode: PermissionMode): string {
  if (mode === 'ask') return t('approvals.modeAskDesc')
  if (mode === 'bypass') return t('approvals.modeBypassDesc')
  return t('approvals.modeAutoDesc')
}

/** What Bypass permissions gives up, said where it is about to be chosen. */
export function permissionBypassWarning(): string {
  return t('approvals.modeBypassWarning')
}

/** Ask, Auto, Bypass permissions: the choices of `permissions.mode`. */
export function permissionModeOptions(): ReadonlyArray<ModeOption> {
  return PERMISSION_MODES.map((value) => ({
    value,
    label: permissionModeLabel(value),
    desc: permissionModeDesc(value),
  }))
}

/**
 * The choices of one session or job: Default first, then the three modes.
 * `inherited`, when known, is the mode Default stands for and is named in its
 * label ("Default (Auto)").
 */
export function permissionChoiceOptions(
  inherited?: PermissionMode | '',
): ReadonlyArray<ModeOption<PermissionChoice>> {
  return [
    {
      value: 'default',
      label: inherited
        ? t('approvals.modeDefaultNamed', { mode: permissionModeLabel(inherited) })
        : t('approvals.modeDefaultLabel'),
      desc: t('approvals.modeDefaultDesc'),
    },
    ...permissionModeOptions(),
  ]
}

/** The label of a choice, `default` included. */
export function permissionChoiceLabel(choice: PermissionChoice): string {
  return choice === 'default' ? t('approvals.modeDefaultLabel') : permissionModeLabel(choice)
}

// Ask is the careful mode, Auto the everyday one, Bypass the hazard.
export type Tone = 'ok' | 'warn' | 'danger'
export function permissionModeTone(mode: string): Tone {
  return mode === 'bypass' ? 'danger' : 'ok'
}
