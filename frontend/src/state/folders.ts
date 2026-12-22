import { create } from 'zustand';

import { api, call } from '../api/client';
import { errorMessage } from '../api/errors';
import type { Folder } from '../api/types';
import { useBrowse } from './browse';
import { useLive } from './events';
import { useNames } from './names';
import { toastError } from './toast';
import { useUi } from './ui';

/** Safety net: the server no longer returns these folders, but never show them if it does. */
export const isHiddenFolder = (name: string): boolean => name.trim().toLowerCase() === '[originals]';

interface FoldersState {
  /** Visible children by parent ID ("null" is the top level). */
  children: Record<string, Folder[]>;
  open: Set<number>;
  /** The row that has the keyboard focus (or is the tab stop). */
  focus: number | null;
  /** The library state the loaded children belong to. */
  loadedEpoch: number | null;
  /** The last "go to the current folder" request that the tree has acted on. */
  handledFocusRequest: number;
}

const initial = (): FoldersState => ({ children: {}, open: new Set(), focus: null, loadedEpoch: null, handledFocusRequest: useUi.getState().folderFocusRequest });

/** The folder tree's state lives here, so it survives switching sidebar tabs. Cleared on sign-out. */
export const useFolders = create<FoldersState>(() => initial());

let loadedKeys = new Set<string>();

export function resetFolders(): void {
  loadedKeys = new Set();
  useFolders.setState(initial());
}

export async function loadChildren(parent: number | null): Promise<void> {
  const key = String(parent);
  try {
    const { items } = await call(api.GET('/folders', { params: { query: parent ? { parent_id: parent } : {} } }));
    loadedKeys.add(key);
    useNames.getState().addFolders(items);
    if (parent === null) useNames.getState().setSourceCount(items.filter(isSourceRoot).length || 1);
    useFolders.setState((s) => ({ children: { ...s.children, [key]: items.filter((f) => !isHiddenFolder(f.name)) } }));
    // With one source the tree starts at its root's children, so they are needed at once.
    const only = soleRoot(items);
    if (parent === null && only) await loadChildren(only.id);
  } catch (e) {
    toastError(errorMessage(e));
  }
}

/** The top level of the server lists one root folder per source, named with the source's name. */
export function isSourceRoot(f: Folder): boolean {
  return f.parent_id === null && f.relative_path === '';
}

/** The only source's root, when there is exactly one: its folders are then the top of the tree. */
export function soleRoot(items: Folder[] | undefined): Folder | null {
  return items && items.length === 1 && isSourceRoot(items[0]!) ? items[0]! : null;
}

export function isLoaded(parent: number | null): boolean {
  return loadedKeys.has(String(parent));
}

/** Load the top level, and again everything already open when the library changed since the last load. */
export async function syncFolders(epoch: number = useLive.getState().epoch): Promise<void> {
  const s = useFolders.getState();
  if (s.loadedEpoch !== epoch) {
    useFolders.setState({ loadedEpoch: epoch });
    await Promise.all([loadChildren(null), ...[...s.open].map((id) => loadChildren(id))]);
  } else if (!isLoaded(null)) await loadChildren(null);
}

export interface Visible {
  folder: Folder;
  depth: number;
}

/** The rows on screen from the top: a collapsed folder counts as one row. */
export function visibleFolders(children: Record<string, Folder[]>, open: Set<number>): Visible[] {
  const out: Visible[] = [];
  const only = soleRoot(children['null']);
  const walk = (parent: number | null, depth: number) => {
    for (const folder of children[String(parent)] ?? []) {
      out.push({ folder, depth });
      if (open.has(folder.id)) walk(folder.id, depth + 1);
    }
  };
  if (only) walk(only.id, 0);
  else walk(null, 0);
  return out;
}

export function toggleFolder(folder: Folder, force?: boolean): void {
  if (folder.folder_count === 0) return;
  const open = new Set(useFolders.getState().open);
  const wantOpen = force ?? !open.has(folder.id);
  if (wantOpen) {
    open.add(folder.id);
    if (!isLoaded(folder.id)) void loadChildren(folder.id);
  } else open.delete(folder.id);
  useFolders.setState({ open });
}

/** Choose the next or previous visible row, or the first or last when no folder is chosen. */
export async function stepFolder(direction: 1 | -1): Promise<void> {
  await syncFolders();
  const { children, open } = useFolders.getState();
  const rows = visibleFolders(children, open);
  if (rows.length === 0) return;
  const chosen = useBrowse.getState().filter.folder_id;
  let index = chosen === undefined ? -1 : rows.findIndex((r) => r.folder.id === chosen);
  if (chosen !== undefined && index < 0) {
    // Hidden inside a collapsed folder: start from the nearest visible ancestor.
    const names = useNames.getState().folders;
    for (let at = names[chosen]?.parent ?? null, guard = 0; at !== null && index < 0 && guard < 20; at = names[at]?.parent ?? null, guard++) {
      index = rows.findIndex((r) => r.folder.id === at);
    }
  }
  const next = index < 0 ? (direction === 1 ? 0 : rows.length - 1) : index + direction;
  const row = rows[next];
  if (!row || row.folder.id === chosen) return;
  useBrowse.getState().chooseFolder(row.folder.id);
}
