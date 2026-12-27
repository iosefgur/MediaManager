import { create } from 'zustand';

import { api, call } from '../api/client';
import { ApiError } from '../api/errors';
import type { Source } from '../api/types';
import { useBrowse } from './browse';
import { folderSource, useNames } from './names';

interface SourcesState {
  /** Every source, in use first, then removed ones (admin only). Null until loaded. */
  items: Source[] | null;
  failed: boolean;
}

export const useSources = create<SourcesState>(() => ({ items: null, failed: false }));

export function resetSources(): void {
  useSources.setState({ items: null, failed: false });
}

export async function loadSources(): Promise<void> {
  try {
    const { items } = await call(api.GET('/sources'));
    useSources.setState({ items, failed: false });
  } catch {
    useSources.setState({ failed: true });
  }
}

/** Sources in use (not removed). */
export function inUse(items: Source[] | null): Source[] {
  return (items ?? []).filter((s) => s.removed_at === null);
}

/**
 * The server says a source changed. The top-level folders are fetched again through the epoch bump in
 * the event handler. If the chosen folder was in a source that is now removed, show all photos: that
 * folder now answers 404 and would show nothing.
 */
export function onSourceChanged(sourceId: number, change: string): void {
  const chosen = useBrowse.getState().filter.folder_id;
  if (chosen === undefined || folderSource(useNames.getState().folders, chosen) !== sourceId) return;
  if (change === 'removed') {
    useBrowse.getState().showAll();
    return;
  }
  if (change === 'updated') void leaveHiddenFolder(sourceId, chosen);
}

/** A new scope can put the chosen folder out of scope: it then answers 404, so go to the source's top folder. */
async function leaveHiddenFolder(sourceId: number, folderId: number): Promise<void> {
  try {
    await call(api.GET('/folders', { params: { query: { parent_id: folderId } } }));
  } catch (e) {
    if (!(e instanceof ApiError) || e.status !== 404) return;
    if (useBrowse.getState().filter.folder_id !== folderId) return;
    const folders = useNames.getState().folders;
    const root = Object.entries(folders).find(([, f]) => f.root === true && f.sourceId === sourceId);
    if (root) useBrowse.getState().chooseFolder(Number(root[0]));
    else useBrowse.getState().showAll();
  }
}
