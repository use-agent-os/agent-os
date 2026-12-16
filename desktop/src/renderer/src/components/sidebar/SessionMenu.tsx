import {
  Archive,
  ArchiveRestore,
  Copy,
  Download,
  Mail,
  MailOpen,
  Pencil,
  Pin,
  PinOff,
  Trash2,
} from 'lucide-react'
import { MenuItem, MenuSep } from '~/components/menu/PopMenu'
import { t } from '~/i18n'
import { toast } from 'sonner'
import { useSessionMarks } from '~/stores/session-marks'
import { isPinned, type SessionRow } from '~/stores/sessions'
import { usePinSessions, type useSessionActions } from './session-actions'

/**
 * The rows of a session's context menu. Rendered inside a PopMenu; the
 * parent owns the two things that outlive the menu (the rename field and
 * the delete alert).
 */
export function SessionMenuItems({
  row,
  actions,
  onRename,
  onDelete,
}: {
  row: SessionRow
  actions: ReturnType<typeof useSessionActions>
  onRename: () => void
  onDelete: () => void
}) {
  const marks = useSessionMarks()
  const pin = usePinSessions()
  const pinned = isPinned(row)
  const archived = marks.archived.has(row.key)
  const unread = marks.unread.has(row.key)

  return (
    <>
      <MenuItem icon={Pencil} label={t('session.menu.rename')} onSelect={onRename} />
      <MenuItem
        icon={pinned ? PinOff : Pin}
        label={pinned ? t('session.menu.unpin') : t('session.menu.pin')}
        onSelect={() => void pin([row.key], !pinned)}
      />
      <MenuItem
        icon={unread ? MailOpen : Mail}
        label={unread ? t('session.menu.markRead') : t('session.menu.markUnread')}
        onSelect={() => marks.setUnread(row.key, !unread)}
      />
      <MenuItem
        icon={Copy}
        label={t('session.menu.copyId')}
        onSelect={() => void actions.copyId()}
      />
      <MenuSep />
      <MenuItem
        icon={Download}
        label={t('session.menu.export')}
        onSelect={() => void actions.exportMarkdown()}
      />
      <MenuSep />
      <MenuItem
        icon={archived ? ArchiveRestore : Archive}
        label={archived ? t('session.menu.unarchive') : t('session.menu.archive')}
        onSelect={() => {
          marks.setArchived(row.key, !archived)
          toast.success(archived ? t('session.toast.unarchived') : t('session.toast.archived'), {
            id: 'session-archive',
          })
        }}
      />
      <MenuItem icon={Trash2} tone="danger" label={t('session.menu.delete')} onSelect={onDelete} />
    </>
  )
}
