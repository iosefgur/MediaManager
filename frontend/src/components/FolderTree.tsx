import { useCallback, useEffect, useRef, useState } from 'react';

import { api, call } from '../api/client';
import { errorMessage } from '../api/errors';
import type { Folder } from '../api/types';
import { t } from '../i18n/strings';
import { useBrowse } from '../state/browse';
import { showMenu, showMenuAt, type MenuItem } from '../state/contextMenu';
import { useLive } from '../state/events';
import { useNames } from '../state/names';
import { toastError } from '../state/toast';

/** Safety net: the server no longer returns these folders, but never show them if it does. */
export const isHiddenFolder = (name: string): boolean => name.trim().toLowerCase() === '[originals]';

interface Visible {
  folder: Folder;
  depth: number;
}

export function FolderTree() {
  const epoch = useLive((s) => s.epoch);
  const selected = useBrowse((s) => s.filter.folder_id);
  const patchFilter = useBrowse((s) => s.patchFilter);
  const unsetFilter = useBrowse((s) => s.unsetFilter);
  const [children, setChildren] = useState<Record<string, Folder[]>>({});
  const [open, setOpen] = useState<Set<number>>(new Set());
  const [focus, setFocus] = useState<number | null>(null);
  const loaded = useRef<Set<string>>(new Set());
  const refs = useRef<Map<number, HTMLElement>>(new Map());

  const load = useCallback(async (parent: number | null) => {
    const key = String(parent);
    try {
      const { items } = await call(api.GET('/folders', { params: { query: parent ? { parent_id: parent } : {} } }));
      loaded.current.add(key);
      useNames.getState().addFolders(items);
      setChildren((c) => ({ ...c, [key]: items.filter((f) => !isHiddenFolder(f.name)) }));
    } catch (e) {
      toastError(errorMessage(e));
    }
  }, []);

  // Load again after a reconnect or resync: everything already shown.
  useEffect(() => {
    const keys = ['null', ...[...open].map(String)];
    keys.forEach((k) => void load(k === 'null' ? null : Number(k)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [epoch, load]);

  const visible: Visible[] = [];
  const walk = (parent: number | null, depth: number) => {
    for (const folder of children[String(parent)] ?? []) {
      visible.push({ folder, depth });
      if (open.has(folder.id)) walk(folder.id, depth + 1);
    }
  };
  walk(null, 0);

  function toggle(folder: Folder, force?: boolean) {
    if (folder.folder_count === 0) return;
    const next = new Set(open);
    const wantOpen = force ?? !next.has(folder.id);
    if (wantOpen) {
      next.add(folder.id);
      if (!loaded.current.has(String(folder.id))) void load(folder.id);
    } else next.delete(folder.id);
    setOpen(next);
  }

  function choose(folder: Folder | null) {
    if (folder) patchFilter({ folder_id: folder.id, include_subfolders: true });
    else unsetFilter('folder_id', 'include_subfolders');
  }

  function folderMenu(folder: Folder): MenuItem[] {
    const isOpen = open.has(folder.id);
    return [
      { id: 'folder-show', label: t('folderShow'), onSelect: () => choose(folder) },
      { id: 'folder-only', label: t('folderShowOnly'), onSelect: () => patchFilter({ folder_id: folder.id, include_subfolders: false }) },
      { id: 'folder-sep', separator: true },
      ...(folder.folder_count > 0 ? [{ id: 'folder-toggle', label: isOpen ? t('folderCollapse') : t('folderExpand'), onSelect: () => toggle(folder) }] : []),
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
    const item = visible[index]!;
    const rtl = getComputedStyle(e.currentTarget).direction === 'rtl';
    const expandKey = rtl ? 'ArrowLeft' : 'ArrowRight';
    const collapseKey = rtl ? 'ArrowRight' : 'ArrowLeft';
    if (e.key === 'ArrowDown') focusIndex(Math.min(visible.length - 1, index + 1));
    else if (e.key === 'ArrowUp') focusIndex(Math.max(0, index - 1));
    else if (e.key === expandKey) {
      if (item.folder.folder_count > 0 && !open.has(item.folder.id)) toggle(item.folder, true);
      else focusIndex(Math.min(visible.length - 1, index + 1));
    } else if (e.key === collapseKey) {
      if (open.has(item.folder.id)) toggle(item.folder, false);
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

  const tabStop = focus !== null && visible.some((v) => v.folder.id === focus) ? focus : visible[0]?.folder.id;

  return (
    <div className="tree-wrap" data-testid="folder-tree">
      <button type="button" data-testid="folder-all" className={`tree-all${selected === undefined ? ' current' : ''}`} onClick={() => choose(null)}>
        {t('allPhotos')}
      </button>
      {visible.length === 0 && <p className="hint">{t('noFolders')}</p>}
      <ul role="tree" aria-label={t('tabFolders')} className="tree">
        {visible.map(({ folder, depth }, index) => {
          const isOpen = open.has(folder.id);
          return (
            <li
              key={folder.id}
              role="treeitem"
              aria-level={depth + 1}
              aria-expanded={folder.folder_count > 0 ? isOpen : undefined}
              aria-selected={selected === folder.id}
              data-testid="folder-row"
              data-folder-id={folder.id}
            >
              <div
                className={`tree-row${selected === folder.id ? ' current' : ''}`}
                style={{ paddingInlineStart: depth * 14 }}
                onContextMenu={(e) => showMenu(e, folderMenu(folder))}
              >
                <button
                  type="button"
                  tabIndex={-1}
                  className="tree-toggle"
                  data-testid="folder-toggle"
                  aria-label={t(isOpen ? 'collapseFolder' : 'expandFolder', { name: folder.name })}
                  onClick={() => toggle(folder)}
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
                  onFocus={() => setFocus(folder.id)}
                  onClick={() => choose(folder)}
                  onKeyDown={(e) => onKeyDown(e, index)}
                >
                  <span className="name">{folder.name}</span>
                  <span className="count">{folder.asset_count > 0 ? folder.asset_count : ''}</span>
                </button>
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
