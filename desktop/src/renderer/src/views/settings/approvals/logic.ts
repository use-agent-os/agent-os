import {
  configuredPermissionMode,
  normalizePermissionMode,
  type PermissionMode,
} from '@/services/approval-monitor'
import { fieldErrors, isRevisionConflict, isWriteBlocked } from '@/views/config/errors'
import type { SettingsSnapshot } from '@/views/settings/snapshot'

/** Settings › Approvals: the saved permission mode, and what a refused save means. */

export const MODE_PATH = 'permissions.mode'

/** What an older config may hold in `permissions.default_mode`. */
const LEGACY = new Set(['off', 'restricted', 'on', 'bypass', 'full'])

export type SavedMode =
  /** `from`: the setting itself, what an older config's setting stands for, or neither. */
  | { kind: 'known'; mode: PermissionMode; from: 'mode' | 'legacy' | 'unset' }
  /** The reply has no permissions, or a value this app does not know. */
  | { kind: 'invalid' }

/**
 * The saved mode. A reply that cannot be read is said to be so: it must not
 * look like an unset value, which means Auto.
 */
export function savedMode(snapshot: SettingsSnapshot): SavedMode {
  const config = snapshot.config as { permissions?: unknown } | null | undefined
  const permissions = config?.permissions
  if (!permissions || typeof permissions !== 'object' || Array.isArray(permissions)) {
    return { kind: 'invalid' }
  }
  const { mode, default_mode: legacy } = permissions as { mode?: unknown; default_mode?: unknown }
  if (mode !== undefined && mode !== null) {
    const known = normalizePermissionMode(mode)
    return known ? { kind: 'known', mode: known, from: 'mode' } : { kind: 'invalid' }
  }
  if (legacy !== undefined && legacy !== null && !LEGACY.has(legacy as string)) {
    return { kind: 'invalid' }
  }
  const effective = configuredPermissionMode({ default_mode: legacy })
  // The gateway reports `bypass` for a config that never set it, too: that is Auto either way.
  const from = !legacy || legacy === 'bypass' ? 'unset' : 'legacy'
  return { kind: 'known', mode: effective, from }
}

/** The mode the user picked, with the configuration it was picked on. */
export interface ModeDraft {
  mode: PermissionMode
  revision: string | null
}

export type SaveFailure = 'stale' | 'blocked' | 'refused' | 'invalid' | 'other'

const REFUSED = new Set(['UNAUTHORIZED', 'FORBIDDEN', 'NOT_PAIRED'])

export function isUnauthorized(error: unknown): boolean {
  const code = (error as { code?: unknown } | null)?.code
  return typeof code === 'string' && (REFUSED.has(code) || /signature_required$/i.test(code))
}

/**
 * Why a save failed, and the gateway's own words where they help. A write
 * refused because of who asks has no code of its own, only its wording
 * (`config_commit.refuse_agent_operator_only_change`).
 */
export function saveFailure(error: unknown): { kind: SaveFailure; message: string } {
  const message = error instanceof Error ? error.message : String(error)
  if (isRevisionConflict(error)) return { kind: 'stale', message }
  if (isWriteBlocked(error)) return { kind: 'blocked', message }
  if (isUnauthorized(error) || /the user['’]s to change|gateway owner/i.test(message)) {
    return { kind: 'refused', message }
  }
  const field = fieldErrors(error)[MODE_PATH]
  if (field) return { kind: 'invalid', message: field }
  return { kind: 'other', message }
}
