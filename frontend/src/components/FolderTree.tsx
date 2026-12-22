import { useEffect, useRef } from 'react';

import type { Folder } from '../api/types';
import { t } from '../i18n/strings';
import { followRowId } from '../lib/folderTitle';
import { formatNumber } from '../lib/format';
import { useBrowse } from '../state/browse';
import { showMenu, showMenuAt, type MenuItem } from '../state/contextMenu';
import { useLive } from '../state/events';
import { isHiddenFolder as hidden, isSourceRoot, syncFolders, toggleFolder, useFolders, visibleFolders } from '../state/folders';
import { folderTrail, useNames } from '../state/names';
import { useFollowDay } from '../state/topDay';
import { useUi } from '../state/ui';

/** Safety net: the server no longer returns these folders, but never show them if it does. */
export const isHiddenFolder = hidden;

/** Files in the folder and everything below it, on the NAS and saved on this PC. */
export function folderTotal(folder: Folder): number {
  return (folder.total_file_count ?? 0) + (folder.total_local_file_count ?? 0);
}

export function FolderTree() {
  const epoch = useLive((s) => s.epoch);
  const selected = useBrowse((s) => s.filter.folder_id);
  const chooseFolder = useBrowse((s) => s.chooseFolder);
  const showAll = useBrowse((s) => s.showAll);
  const children = useFolders((s) => s.children);
  const open = useFolders((s) => s.open);
  const focus = useFolders((s) => s.focus);
  const handled = useFolders((s) => s.handledFocusRequest);
  const focusRequest = useUi((s) => s.folderFocusRequest);
  const names = useNames((s) => s.folders);
  const followDay = useFollowDay();
  const unavailable = useLive((s) => s.status?.unavailable_source_ids);
  const refs = useRef<Map<number, HTMLElement>>(new Map());
  const setFocus = (id: number | null) => useFolders.setState({ focus: id });

  // Load the top level and everything open; again after a reconnect or resync.
  useEffect(() => {
    void syncFolders(epoch);
  }, [epoch]);

  const visible = visibleFolders(children, open);
  const hasSelected = selected !== undefined && visible.some((v) => v.folder.id === selected);
  const tabStop = focus !== null && visible.some((v) => v.folder.id === focus) ? focus : visible[0]?.folder.id;

  // The folder chosen (from anywhere) is brought into view once its row exists.
  const scrolled = useRef<number | null>(null);
  useEffect(() => {
    if (selected === undefined) {
      scrolled.current = null;
      return;
    }
    const el = refs.current.get(selected);
    if (!el || scrolled.current === selected) return;
    scrolled.current = selected;
    el.scrollIntoView?.({ block: 'nearest' });
  }, [selected, hasSelected]);

  // The G key: put the keyboard focus on the current folder (or the first row).
  useEffect(() => {
    if (focusRequest === handled) return;
    const target = hasSelected ? selected : visible[0]?.folder.id;
    const el = target === undefined ? undefined : refs.current.get(target);
    if (!el) return;
    useFolders.setState({ handledFocusRequest: focusRequest, focus: target ?? null });
    el.focus();
    el.scrollIntoView?.({ block: 'nearest' });
  });

  const followId =
    followDay && selected !== undefined
      ? followRowId(
          folderTrail(names, selected),
          selected,
          followDay,
          (id) => children[String(id)],
          (id) => open.has(id),
        )
      : null;

  function choose(folder: Folder | null) {
    if (folder) chooseFolder(folder.id);
    else showAll();
  }

  function folderMenu(folder: Folder): MenuItem[] {
    const isOpen = open.has(folder.id);
    return [
      { id: 'folder-show', label: t('folderShow'), onSelect: () => choose(folder) },
      { id: 'folder-only', label: t('folderShowOnly'), onSelect: () => chooseFolder(folder.id, false) },
      { id: 'folder-sep', separator: true },
      ...(folder.folder_count > 0 ? [{ id: 'folder-toggle', label: isOpen ? t('folderCollapse') : t('folderExpand'), onSelect: () => toggleFolder(folder) }] : []),
      { id: 'folder-all', label: t('allPhotos'), onSelect: () => choose(null) },
    ];
  }

  function focusIndex(i: number) {
    const item = visible[i];
    if (!item) return;
    setFocus(item.folder.id);
    refs.current.get(item.folder.id)?.focus();
  }

  function onKeyDown(e: React.KeyboardEvent, index: number) {
    // Alt+arrows belong to the window (history, next folder); other combinations are not ours.
    if (e.altKey || e.ctrlKey || e.metaKey) return;
    const item = visible[index]!;
    const rtl = getComputedStyle(e.currentTarget).direction === 'rtl';
    const expandKey = rtl ? 'ArrowLeft' : 'ArrowRight';
    const collapseKey = rtl ? 'ArrowRight' : 'ArrowLeft';
    if (e.key === 'ArrowDown') focusIndex(Math.min(visible.length - 1, index + 1));
    else if (e.key === 'ArrowUp') focusIndex(Math.max(0, index - 1));
    else if (e.key === expandKey) {
      if (item.folder.folder_count > 0 && !open.has(item.folder.id)) toggleFolder(item.folder, true);
      else focusIndex(Math.min(visible.length - 1, index + 1));
    } else if (e.key === collapseKey) {
      if (open.has(item.folder.id)) toggleFolder(item.folder, false);
      else {
        const parentIdx = visible.findIndex((v) => v.folder.id === item.folder.parent_id);
        if (parentIdx >= 0) focusIndex(parentIdx);
      }
    } else if (e.key === 'Enter' || e.key === ' ') choose(item.folder);
    else if (e.key === 'ContextMenu' || (e.key === 'F10' && e.shiftKey)) showMenuAt(e.currentTarget, folderMenu(item.folder));
    else if (e.key === 'Home') focusIndex(0);
    else if (e.key === 'End') focusIndex(visible.length - 1);
    else return;
    e.preventDefault();
  }

  return (
    <div className="tree-wrap" data-testid="folder-tree">
      <button type="button" data-testid="folder-all" className={`tree-all${selected === undefined ? ' current' : ''}`} aria-current={selected === undefined ? 'true' : undefined} onClick={() => choose(null)}>
        {t('allPhotos')}
      </button>
      {visible.length === 0 && <p className="hint">{t('noFolders')}</p>}
      <ul role="tree" aria-label={t('tabFolders')} className="tree">
        {visible.map(({ folder, depth }, index) => {
          const isOpen = open.has(folder.id);
          const current = selected === folder.id;
          const total = folderTotal(folder);
          const hint = t('folderTotalHint', { count: formatNumber(total) });
          return (
            <li
              key={folder.id}
              role="treeitem"
              aria-level={depth + 1}
              aria-expanded={folder.folder_count > 0 ? isOpen : undefined}
              aria-selected={current}
              data-testid="folder-row"
              data-folder-id={folder.id}
            >
              <div
                className={`tree-row${current ? ' current' : ''}${!current && followId === folder.id ? ' follow' : ''}`}
                style={{ paddingInlineStart: depth * 14 }}
                onContextMenu={(e) => showMenu(e, folderMenu(folder))}
              >
                <button
                  type="button"
                  tabIndex={-1}
                  className="tree-toggle"
                  data-testid="folder-toggle"
                  aria-label={t(isOpen ? 'collapseFolder' : 'expandFolder', { name: folder.name })}
                  onClick={() => toggleFolder(folder)}
                  style={{ visibility: folder.folder_count > 0 ? 'visible' : 'hidden' }}
                >
                  <span aria-hidden="true" className={isOpen ? 'chev open' : 'chev'} />
                </button>
                <button
                  type="button"
                  ref={(el) => {
                    if (el) refs.current.set(folder.id, el);
                    else refs.current.delete(folder.id);
                  }}
                  tabIndex={folder.id === tabStop ? 0 : -1}
                  className="tree-name"
                  data-testid="folder-name"
                  dir="auto"
                  aria-current={current ? 'true' : undefined}
                  onFocus={() => setFocus(folder.id)}
                  onClick={() => choose(folder)}
                  onKeyDown={(e) => onKeyDown(e, index)}
                >
                  <span className="name">{folder.name}</span>
                  {isSourceRoot(folder) && unavailable?.includes(folder.source_id) && (
                    <span className="pill warn" data-testid="source-unavailable" title={t('sourceUnavailableHint')}>
                      {t('sourceUnavailable')}
                    </span>
                  )}
                  {total > 0 && (
                    <span className="count" data-testid="folder-total" title={hint}>
                      <span aria-hidden="true">{formatNumber(total)}</span>
                      <span className="sr-only">{hint}</span>
                    </span>
                  )}
                </button>
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
