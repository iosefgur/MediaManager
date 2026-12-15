import { Fragment, useEffect } from 'react';

import { t } from '../i18n/strings';
import { folderTitleText } from '../lib/folderTitle';
import { formatDay } from '../lib/format';
import { useBrowse } from '../state/browse';
import { syncFolders } from '../state/folders';
import { folderTrail, useNames } from '../state/names';
import { useFollowDay } from '../state/topDay';

/**
 * A fixed title above the photos while a folder is chosen: the folder's date or name, and its path.
 * With subfolders and a sort by date it follows scrolling and shows the day at the top instead.
 * It is not a live region, so a screen reader does not announce every change of day.
 */
export function FolderTitle() {
  const folderId = useBrowse((s) => s.filter.folder_id);
  const browsing = useBrowse((s) => s.mode === 'browse' && !s.search && s.filter.set_id === undefined);
  const names = useNames((s) => s.folders);
  const followDay = useFollowDay();
  const known = folderId !== undefined && names[folderId] !== undefined;

  // A folder chosen before the tree was loaded (history, restart): load the tree to learn its name.
  useEffect(() => {
    if (folderId !== undefined && !known) void syncFolders();
  }, [folderId, known]);

  if (folderId === undefined || !browsing) return null;
  const trail = folderTrail(names, folderId);
  const title = followDay ? formatDay(followDay) : folderTitleText(trail, t('tabFolders'));
  const showPath = trail.length > 0 && !(trail.length === 1 && title === trail[0]);

  return (
    <div className="folder-title" data-testid="folder-title" role="group" aria-label={t('folderTitleLabel')}>
      <h2 dir="auto" data-testid="folder-title-text">
        {title}
      </h2>
      {showPath && (
        <span className="folder-path" data-testid="folder-path" dir="auto" title={trail.join(' › ')}>
          <span className="sr-only">{t('folderPathLabel')}: </span>
          {trail.map((name, i) => (
            <Fragment key={i}>
              {i > 0 && <span aria-hidden="true"> › </span>}
              <bdi>{name}</bdi>
            </Fragment>
          ))}
        </span>
      )}
    </div>
  );
}
