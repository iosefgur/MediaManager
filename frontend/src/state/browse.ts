import { create } from 'zustand';

import type { AssetFilter, AssetSort } from '../api/types';
import { t } from '../i18n/strings';
import { DEFAULT_FILTER, normalizeFilter } from '../lib/filter';
import { rememberGroupCount } from './faceGroups';
import { toast } from './toast';

/** Order of search results; `best` is by match and has no day headers. */
export type SearchSort = 'best' | 'taken_desc' | 'taken_asc';

export type BrowseMode = 'browse' | 'duplicates' | 'similar';

interface BrowseState {
  filter: AssetFilter;
  sort: AssetSort;
  /** Committed search text; empty means no search. */
  search: string;
  /** Order of search results (newest first by default). Names-only searches use `sort` like any list. */
  searchSort: SearchSort;
  /** Also list photos found only by a weak match of meaning. Off for every new search. */
  includeWeak: boolean;
  setSearchSort: (sort: SearchSort) => void;
  setIncludeWeak: (on: boolean) => void;
  mode: BrowseMode;
  /** The photo whose look-alikes are shown when `mode` is `similar`. */
  similarTo: number | null;
  showSimilar: (assetId: number) => void;
  patchFilter: (patch: Partial<AssetFilter>) => void;
  unsetFilter: (...keys: (keyof AssetFilter)[]) => void;
  applyView: (filter: AssetFilter, sort: AssetSort) => void;
  /** Show one folder: drops every other filter, the set, the search and the duplicate or similar view; keeps the sort. */
  chooseFolder: (id: number, includeSubfolders?: boolean) => void;
  /** Show one person's photos: like chooseFolder, drops every other filter, the set, the search and the duplicate or similar view. */
  showPerson: (id: number) => void;
  /** Show the photos with all of these people (at most 20): the same reset as `showPerson`. */
  showPeople: (ids: number[]) => void;
  /** Show the photos of one group of unnamed faces, the same way. `count` (faces) is for the chip. */
  showGroup: (id: number, count?: number) => void;
  /** The shown group is gone (rebuilt): show all photos, with a short message when `notify`. */
  dropGroup: (notify: boolean) => void;
  showAll: () => void;
  clearFilters: () => void;
  setSort: (sort: AssetSort) => void;
  setSearch: (text: string) => void;
  setMode: (mode: BrowseMode) => void;
  openSet: (id: number) => void;
  closeSet: () => void;
}

export const useBrowse = create<BrowseState>((set) => ({
  filter: { ...DEFAULT_FILTER },
  sort: 'taken_desc',
  search: '',
  searchSort: 'taken_desc',
  includeWeak: false,
  setSearchSort: (searchSort) => set({ searchSort }),
  setIncludeWeak: (includeWeak) => set({ includeWeak }),
  mode: 'browse',
  similarTo: null,
  showSimilar: (assetId) => set({ similarTo: assetId, mode: 'similar', search: '' }),
  patchFilter: (patch) => set((s) => ({ filter: normalizeWithDefault({ ...s.filter, ...patch }), mode: 'browse' })),
  unsetFilter: (...keys) =>
    set((s) => {
      const next = { ...s.filter };
      for (const k of keys) delete next[k];
      return { filter: normalizeWithDefault(next) };
    }),
  applyView: (filter, sort) =>
    set({ filter: normalizeWithDefault(filter), sort: sort === 'set_order' ? 'taken_desc' : sort, search: '', mode: 'browse' }),
  chooseFolder: (id, includeSubfolders = true) =>
    set((s) => ({
      filter: { ...DEFAULT_FILTER, folder_id: id, include_subfolders: includeSubfolders },
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      search: '',
      mode: 'browse',
      similarTo: null,
    })),
  showPerson: (id) =>
    set((s) => ({
      filter: { ...DEFAULT_FILTER, person_ids: [id] },
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      search: '',
      mode: 'browse',
      similarTo: null,
    })),
  showPeople: (ids) =>
    set((s) => ({
      filter: { ...DEFAULT_FILTER, person_ids: [...new Set(ids)].slice(0, 20) },
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      search: '',
      mode: 'browse',
      similarTo: null,
    })),
  showGroup: (id, count) => {
    if (count !== undefined) rememberGroupCount(id, count);
    set((s) => ({
      filter: { ...DEFAULT_FILTER, face_cluster_id: id },
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      search: '',
      mode: 'browse',
      similarTo: null,
    }));
  },
  dropGroup: (notify) => {
    if (useBrowse.getState().filter.face_cluster_id === undefined) return;
    useBrowse.getState().showAll();
    if (notify) toast(t('groupShownGone'));
  },
  showAll: () =>
    set((s) => ({
      filter: { ...DEFAULT_FILTER },
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      search: '',
      mode: 'browse',
      similarTo: null,
    })),
  clearFilters: () => set((s) => ({ filter: { ...DEFAULT_FILTER, ...(s.filter.set_id ? { set_id: s.filter.set_id } : {}) }, mode: 'browse' })),
  setSort: (sort) => set({ sort }),
  setSearch: (search) => set((s) => ({ search, mode: 'browse', includeWeak: search === s.search ? s.includeWeak : false })),
  setMode: (mode) => set({ mode, search: '' }),
  openSet: (id) => set({ filter: { ...DEFAULT_FILTER, set_id: id }, sort: 'set_order', search: '', mode: 'browse' }),
  closeSet: () =>
    set((s) => {
      const next = { ...s.filter };
      delete next.set_id;
      return { filter: next, sort: s.sort === 'set_order' ? 'taken_desc' : s.sort };
    }),
}));

function normalizeWithDefault(filter: AssetFilter): AssetFilter {
  const clean = normalizeFilter(filter);
  return { versions: 'latest', ...clean };
}

/** Back to the start: all photos, no search or filter. Used when the account changes or ends. */
export function resetBrowse(): void {
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', searchSort: 'taken_desc', includeWeak: false, mode: 'browse', similarTo: null });
}
