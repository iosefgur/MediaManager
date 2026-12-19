import { create } from 'zustand';

import type { AssetFilter, AssetSort } from '../api/types';
import type { GridApi } from '../components/Grid';
import { filterKey } from '../lib/filter';
import { NavHistory } from '../lib/navHistory';
import { useBrowse, type BrowseMode, type SearchBefore, type SearchSort } from './browse';

/** Everything that makes up "where the user is". Thumbnail size and viewer zoom are not in it. */
export interface NavSnapshot {
  filter: AssetFilter;
  sort: AssetSort;
  search: string;
  searchSort?: SearchSort;
  includeWeak?: boolean;
  before?: SearchBefore | null;
  picked?: number[];
  mode: BrowseMode;
  similarTo?: number | null;
  viewerId: number | null;
}

interface NavState {
  /** The photo open in the viewer, if any. */
  viewerId: number | null;
  /** Scroll position to restore once the grid has enough photos. */
  pendingScroll: number | null;
  canBack: boolean;
  canForward: boolean;
  setViewer: (id: number | null) => void;
  clearPendingScroll: () => void;
}

export const useNav = create<NavState>((set) => ({
  viewerId: null,
  pendingScroll: null,
  canBack: false,
  canForward: false,
  setViewer: (viewerId) => set({ viewerId }),
  clearPendingScroll: () => set({ pendingScroll: null }),
}));

/** The grid registers itself here. */
export const gridApi: { current: GridApi | null } = { current: null };

export const HISTORY_CAP = 100;
let history = new NavHistory<NavSnapshot>(HISTORY_CAP);
let restoring = false;

export function snapshotKey(s: NavSnapshot): string {
  return JSON.stringify([filterKey(s.filter), s.sort, s.search, s.search ? [s.searchSort ?? 'taken_desc', s.includeWeak === true, s.before ? [filterKey(s.before.filter), s.before.sort] : null, s.picked ?? []] : null, s.mode, s.similarTo ?? null, s.viewerId]);
}

function take(): NavSnapshot {
  const b = useBrowse.getState();
  return { filter: b.filter, sort: b.sort, search: b.search, searchSort: b.searchSort, includeWeak: b.includeWeak, before: b.before, picked: b.picked, mode: b.mode, similarTo: b.similarTo, viewerId: useNav.getState().viewerId };
}

const scroll = () => gridApi.current?.getScroll() ?? 0;

function sync(): void {
  useNav.setState({ canBack: history.canBack, canForward: history.canForward });
}

function note(): void {
  if (restoring) return;
  const s = take();
  if (history.record(snapshotKey(s), s, Date.now(), scroll())) sync();
}

function apply(entry: { snapshot: NavSnapshot; scroll: number }): void {
  restoring = true;
  try {
    const s = entry.snapshot;
    useBrowse.setState({ filter: s.filter, sort: s.sort, search: s.search, searchSort: s.searchSort ?? 'taken_desc', includeWeak: s.includeWeak === true, before: s.before ?? null, picked: s.picked ?? [], mode: s.mode, similarTo: s.similarTo ?? null });
    useNav.setState({ viewerId: s.viewerId, pendingScroll: entry.scroll });
  } finally {
    restoring = false;
  }
  sync();
}

export function goBack(): void {
  const entry = history.back(scroll());
  if (entry) apply(entry);
}

export function goForward(): void {
  const entry = history.forward(scroll());
  if (entry) apply(entry);
}

/** Start recording; returns the function that stops it. Also handles Alt+arrows and the mouse buttons. */
export function startNavHistory(): () => void {
  history = new NavHistory<NavSnapshot>(HISTORY_CAP);
  const first = take();
  history.record(snapshotKey(first), first, Date.now(), 0);
  sync();

  const offBrowse = useBrowse.subscribe(note);
  const offNav = useNav.subscribe((s, prev) => {
    if (s.viewerId !== prev.viewerId) note();
  });

  function onKey(e: KeyboardEvent) {
    if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || e.defaultPrevented) return;
    if (e.key === 'ArrowLeft') goBack();
    else if (e.key === 'ArrowRight') goForward();
    else return;
    e.preventDefault();
  }
  // Mouse buttons 3 and 4 are Back and Forward. Stop the web view from also navigating.
  function onMouse(e: MouseEvent) {
    if (e.button !== 3 && e.button !== 4) return;
    e.preventDefault();
    if (e.type === 'mouseup') (e.button === 3 ? goBack : goForward)();
  }
  window.addEventListener('keydown', onKey);
  window.addEventListener('mousedown', onMouse);
  window.addEventListener('mouseup', onMouse);
  window.addEventListener('auxclick', onMouse);
  return () => {
    offBrowse();
    offNav();
    window.removeEventListener('keydown', onKey);
    window.removeEventListener('mousedown', onMouse);
    window.removeEventListener('mouseup', onMouse);
    window.removeEventListener('auxclick', onMouse);
  };
}
