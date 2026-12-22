import { t } from '../i18n/strings';
import { defaultEditor } from '../lib/editors';
import { startEdit } from '../state/edit';
import { useEditors } from '../state/editors';
import type { MenuItem } from '../state/contextMenu';
import { useUi } from '../state/ui';
import { canChangeFiles } from '../lib/permissions';
import { useSession } from '../state/session';

/** "Edit in..." with one entry per editor, or just the way to set them up when there are none. */
export function editMenuItem(assetId: number | null, isVideo = false): MenuItem | null {
  if (!canChangeFiles(useSession.getState().user)) return null;
  // Videos cannot be edited: the entry stays so the reason is visible.
  if (isVideo) return { id: 'edit', label: t('editInDots'), hint: t('videoNotForEditing'), disabled: true, onSelect: () => undefined };
  const list = useEditors.getState().list;
  const preferred = defaultEditor(list);
  const setup: MenuItem = { id: 'edit-setup', label: t('editSetup'), onSelect: () => useUi.getState().openSettings('editors') };
  if (list.editors.length === 0) return { id: 'edit', label: t('editInDots'), disabled: false, onSelect: setup.onSelect };
  const disabled = assetId === null;
  return {
    id: 'edit',
    label: t('editInDots'),
    hint: 'E',
    disabled,
    submenu: [
      ...list.editors.map((e) => ({
        id: `edit-${e.id}`,
        label: e.id === preferred?.id ? t('editInDefault', { editor: e.name }) : t('editIn', { editor: e.name }),
        disabled,
        onSelect: () => assetId !== null && void startEdit(assetId, e.id),
      })),
      { id: 'edit-sep', separator: true },
      setup,
    ],
  };
}
