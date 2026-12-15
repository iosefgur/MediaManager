import { create } from 'zustand';

import { useBrowse } from './browse';
import { useNames } from './names';

/**
 * The day of the first photo at the top of the grid, or null when the grid is not grouped by day.
 * Its own store, so a change of day does not re-render the grid.
 */
export const useTopDay = create<{ day: string | null }>(() => ({ day: null }));

export function setTopDay(day: string | null): void {
  if (useTopDay.getState().day !== day) useTopDay.setState({ day });
}

/** The day the title and the tree follow: only for a chosen folder with subfolders, while the grid is sorted by date. */
export function useFollowDay(): string | null {
  const day = useTopDay((s) => s.day);
  const folderId = useBrowse((s) => s.filter.folder_id);
  const withSub = useBrowse((s) => s.filter.include_subfolders !== false);
  const hasChildren = useNames((s) => (folderId === undefined ? false : s.folders[folderId]?.hasChildren === true));
  return day !== null && folderId !== undefined && withSub && hasChildren ? day : null;
}
