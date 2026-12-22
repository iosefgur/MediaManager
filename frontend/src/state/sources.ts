import { create } from 'zustand';

import { api, call } from '../api/client';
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
  if (change !== 'removed') return;
  const chosen = useBrowse.getState().filter.folder_id;
  if (chosen !== undefined && folderSource(useNames.getState().folders, chosen) === sourceId) useBrowse.getState().showAll();
}
