import { Fragment, useEffect, type ReactNode } from 'react';

import { api, call } from '../api/client';
import { usePersonNames } from '../data/personNames';
import { allNames, joinNames } from '../lib/peopleText';
import { t } from '../i18n/strings';
import { countText, type CountInfo } from '../lib/listCount';
import { folderTitleText } from '../lib/folderTitle';
import { isNarrowed } from '../lib/filter';
import { formatDay } from '../lib/format';
import { useBrowse } from '../state/browse';
import { useSearchPlan } from '../state/searchPlan';
import { syncFolders } from '../state/folders';
import { listApi, useEdges } from '../state/listNav';
import { folderTrail, useNames } from '../state/names';
import { goBack, goForward, useNav } from '../state/nav';
import { useTopDay, useFollowDay } from '../state/topDay';

const NO_IDS: number[] = [];

/** One small icon; arrows that point sideways are mirrored in right-to-left text. */
function Icon({ name }: { name: 'back' | 'forward' | 'top' | 'up' | 'down' | 'end' | 'all' }) {
  const paths: Record<string, ReactNode> = {
    back: <path d="M10 3 5 8l5 5" />,
    forward: <path d="m6 3 5 5-5 5" />,
    top: <path d="M3 3h10M4 12l4-5 4 5" />,
    up: <path d="m4 10 4-4 4 4" />,
    down: <path d="m4 6 4 4 4-4" />,
    end: <path d="M3 13h10M4 4l4 5 4-5" />,
    all: <path d="M2.5 2.5h4.5v4.5H2.5zM9 2.5h4.5v4.5H9zM2.5 9H7v4.5H2.5zM9 9h4.5v4.5H9z" />,
  };
  return (
    <svg className={name === 'back' || name === 'forward' ? 'ic ic-flip' : 'ic'} viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
      {paths[name]}
    </svg>
  );
}

interface NavButton {
  id: string;
  icon: 'back' | 'forward' | 'top' | 'up' | 'down' | 'end' | 'all';
  name: string;
  key: string;
  aria: string;
  disabled: boolean;
  run: () => void;
}

/**
 * The title bar above the photos, the same in every view: what is shown, how many photos, and the
 * buttons for moving through the list. With a folder that has subfolders and a date sort, the title
 * follows scrolling and shows the day at the top. It is not a live region, so a screen reader does not
 * announce every change of day; only the count is.
 */
export function FolderTitle({ count = null }: { count?: CountInfo | null }) {
  const filter = useBrowse((s) => s.filter);
  const mode = useBrowse((s) => s.mode);
  const search = useBrowse((s) => s.search);
  const kind = useSearchPlan((s) => s.kind);
  const searchSort = useBrowse((s) => s.searchSort);
  const sort = useBrowse((s) => s.sort);
  const showAll = useBrowse((s) => s.showAll);
  const folders = useNames((s) => s.folders);
  const setNames = useNames((s) => s.sets);
  const followDay = useFollowDay();
  const topDay = useTopDay((s) => s.day);
  const canBack = useNav((s) => s.canBack);
  const canForward = useNav((s) => s.canForward);
  const atTop = useEdges((s) => s.atTop);
  const atEnd = useEdges((s) => s.atEnd);
  const personName = usePersonNames(filter.person_ids ?? NO_IDS);

  const folderId = filter.folder_id;
  const setId = filter.set_id;
  const browsing = mode === 'browse' && (!search || kind === 'names');
  const known = folderId !== undefined && folders[folderId] !== undefined;
  const setKnown = setId !== undefined && setNames[setId] !== undefined;

  // A folder chosen before the tree was loaded (history, restart): load the tree to learn its name.
  useEffect(() => {
    if (folderId !== undefined && !known) void syncFolders();
  }, [folderId, known]);
  // The same for a set.
  useEffect(() => {
    if (setId === undefined || setKnown) return;
    let alive = true;
    call(api.GET('/sets'))
      .then((r) => alive && useNames.getState().addSets(r.items))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [setId, setKnown]);

  const searchDated = !!search && mode === 'browse' && (kind === 'names' ? sort === 'taken_desc' || sort === 'taken_asc' : kind === 'results' && searchSort !== 'best');
  let title: string;
  let trail: string[] = [];
  let fullTitle: string | undefined;
  if (mode === 'similar') title = t('similarTitle');
  else if (mode === 'duplicates') title = t('duplicates');
  else if (search) {
    title = t('titleSearch', { text: search });
    // A search shown by date: the day at the top is the title, and the search moves to the line below.
    if (searchDated && topDay !== null) {
      trail = [title];
      title = formatDay(topDay);
    }
  }
  else if (setId !== undefined) title = setNames[setId] ?? t('titleSetFallback');
  else if (filter.found_by_scans !== undefined) title = t('scanFoundTitle');
  else if (filter.face_cluster_id !== undefined) title = t('titleGroup');
  else if (filter.person_ids && filter.person_ids.length > 0 && folderId === undefined) {
    const names = filter.person_ids.map(personName);
    title = joinNames(names);
    fullTitle = allNames(names);
  }
  else if (folderId !== undefined) {
    trail = folderTrail(folders, folderId);
    title = followDay ? formatDay(followDay) : folderTitleText(trail, t('titleUnknownFolder'));
  } else title = t('allPhotos');
  const showPath = trail.length > 0 && !(trail.length === 1 && title === trail[0]);
  // The day at the top of the view, in date-sorted lists (a folder with subfolders shows it as the title).
  const dateSorted = browsing && setId === undefined && (sort === 'taken_desc' || sort === 'taken_asc');
  const showDay = dateSorted && !followDay && topDay !== null && !searchDated;
  const isAll = mode === 'browse' && !search && !isNarrowed(filter);

  const key = (name: string, k: string) => t('navWithKey', { name, key: k });
  const buttons: NavButton[] = [
    { id: 'back', icon: 'back', name: t('navBack'), key: 'Alt+←', aria: 'Alt+ArrowLeft', disabled: !canBack, run: goBack },
    { id: 'forward', icon: 'forward', name: t('navForward'), key: 'Alt+→', aria: 'Alt+ArrowRight', disabled: !canForward, run: goForward },
    { id: 'top', icon: 'top', name: t('navTop'), key: 'Home', aria: 'Home', disabled: atTop, run: () => listApi.current?.top() },
    { id: 'pageup', icon: 'up', name: t('navPageUp'), key: 'PgUp', aria: 'PageUp', disabled: atTop, run: () => listApi.current?.pageUp() },
    { id: 'pagedown', icon: 'down', name: t('navPageDown'), key: 'PgDn', aria: 'PageDown', disabled: atEnd, run: () => listApi.current?.pageDown() },
    { id: 'end', icon: 'end', name: t('navEnd'), key: 'End', aria: 'End', disabled: atEnd, run: () => listApi.current?.end() },
    { id: 'all', icon: 'all', name: t('navAll'), key: 'Alt+Home', aria: 'Alt+Home', disabled: isAll, run: showAll },
  ];

  return (
    <div className="folder-title" data-testid="folder-title" role="group" aria-label={t('folderTitleLabel')}>
      <div className="lt-main">
        <h2 dir="auto" data-testid="folder-title-text" title={fullTitle ?? title}>
          {title}
        </h2>
        <div className="lt-sub">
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
          {showDay && (
            <span className="lt-day" data-testid="title-day" dir="auto">
              <span className="sr-only">{t('topDayLabel')}: </span>
              {formatDay(topDay)}
            </span>
          )}
        </div>
      </div>
      <span className="lt-count" data-testid="library-count" aria-live="polite">
        {countText(count)}
      </span>
      <div className="lt-nav" role="toolbar" aria-label={t('listNavLabel')} data-testid="list-nav">
        {buttons.map((b) => (
          <button key={b.id} type="button" className="tb-btn icon" data-testid={`nav-${b.id}`} title={key(b.name, b.key)} aria-label={b.name} aria-keyshortcuts={b.aria} disabled={b.disabled} onClick={b.run}>
            <Icon name={b.icon} />
          </button>
        ))}
      </div>
    </div>
  );
}
