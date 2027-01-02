import { create } from 'zustand';

import type { AssetFilter } from '../api/types';
import { DEFAULT_FILTER, filterKey, withoutPhotoKind } from '../lib/filter';
import { useBrowse } from './browse';

/**
 * Where the grid is, for the title bar's buttons. Its own store, written only when a value changes,
 * so scrolling does not re-render the library.
 */
export const useEdges = create<{ atTop: boolean; atEnd: boolean }>(() => ({ atTop: true, atEnd: true }));

export function setEdges(atTop: boolean, atEnd: boolean): void {
  const s = useEdges.getState();
  if (s.atTop !== atTop || s.atEnd !== atEnd) useEdges.setState({ atTop, atEnd });
}

/** What the title bar and the keyboard can ask of the list. The library registers it. */
export interface ListApi {
  top: () => void;
  end: () => void;
  pageUp: () => void;
  pageDown: () => void;
  /** Jump to the first photo at or after a period ("2019", "2019-06") or to the undated ones. */
  jumpTo: (target: { period: string } | { undated: true }) => void;
  /** True when the loaded photos do not start at the top of the list. */
  hasPrev: () => boolean;
  /** True when more follows the last loaded photo. */
  hasMore: () => boolean;
}
export const listApi: { current: ListApi | null } = { current: null };

/** Which list a face belongs to: the photos of one person, of one group, or all photos (suggestions). */
export type RevealScope = { person: number } | { group: number } | { all: true };

export interface RevealRequest {
  assetId: number;
  scope: RevealScope;
  /** Open the photo in the viewer once it is shown. */
  open: boolean;
  /** The face is on a video: the list must let videos in. */
  isVideo?: boolean;
  token: number;
}

/** Every request gets its own token, so no request can be mistaken for an earlier one. */
let lastToken = 0;

/** A face asks the main window to show its photo. The library answers; see `Library`. */
export const useReveal = create<{ request: RevealRequest | null; reveal: (assetId: number, scope: RevealScope, open?: boolean, isVideo?: boolean) => void; clear: (token: number) => void }>((set, get) => ({
  request: null,
  reveal: (assetId, scope, open = false, isVideo = false) => set({ request: { assetId, scope, open, ...(isVideo ? { isVideo } : {}), token: ++lastToken } }),
  clear: (token) => {
    if (get().request?.token === token) set({ request: null });
  },
}));

/** The face chosen in the people panel. The main window's selection can move it. */
export const useFaceFocus = create<{ chosen: number | null; asset: number | null; choose: (id: number | null, assetId?: number | null) => void }>((set) => ({
  chosen: null,
  asset: null,
  choose: (chosen, asset = null) => set({ chosen, asset }),
}));

// ---- scopes ------------------------------------------------------------------------------------

/** The list lets videos in: Photos + videos (no kind) or Videos only. */
export function kindLetsVideosIn(filter: AssetFilter): boolean {
  return filter.media_kind === undefined || filter.media_kind === 'all' || filter.media_kind === 'video';
}

/** The main window already lists exactly this person's or group's photos (other filters may be on). For a video face the list must also let videos in. */
export function scopeShown(filter: AssetFilter, scope: RevealScope, isVideo = false): boolean {
  if (isVideo && !kindLetsVideosIn(filter)) return false;
  if ('person' in scope) // Several people shown together are not one person's photos: the face then shows that person alone.
  return filter.person_ids?.length === 1 && filter.person_ids[0] === scope.person && filter.face_cluster_id === undefined;
  if ('group' in scope) return filter.face_cluster_id === scope.group;
  // All photos: only the plain list qualifies. A folder, group, person, set, tag or date filter may not list the photo.
  return scopeIsPlain(filter, scope, isVideo);
}

/** The filter is the scope and nothing else, so no other filter can be hiding a photo (or, for a video face, a video). */
export function scopeIsPlain(filter: AssetFilter, scope: RevealScope, isVideo = false): boolean {
  if (isVideo && !kindLetsVideosIn(filter)) return false;
  const plain = 'person' in scope ? { ...DEFAULT_FILTER, person_ids: [scope.person] } : 'group' in scope ? { ...DEFAULT_FILTER, face_cluster_id: scope.group } : DEFAULT_FILTER;
  return filterKey(withoutPhotoKind(filter)) === filterKey(withoutPhotoKind(plain));
}

/** Show the scope's photos with no other filter (this is how "extra filters" are cleared). A video face gets Photos + videos unless the user chose Videos only. */
export function showScope(scope: RevealScope, isVideo = false): void {
  const b = useBrowse.getState();
  if ('person' in scope) b.showPerson(scope.person);
  else if ('group' in scope) b.showGroup(scope.group);
  else b.showAll();
  if (isVideo && !kindLetsVideosIn(useBrowse.getState().filter)) useBrowse.getState().unsetFilter('media_kind');
}
