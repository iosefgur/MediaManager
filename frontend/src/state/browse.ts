import { create } from 'zustand';

import type { AssetFilter, AssetSort } from '../api/types';
import { t } from '../i18n/strings';
import { DEFAULT_FILTER, freshFilter, isNarrowed, normalizeFilter } from '../lib/filter';
import { limitFilter } from '../lib/searchScope';
import { rememberGroupCount } from './faceGroups';
import { toast } from './toast';

/** Order of search results; `best` is by match and has no day headers. */
export type SearchSort = 'best' | 'taken_desc' | 'taken_asc';

export type BrowseMode = 'browse' | 'duplicates' | 'similar';

/** What was chosen before a search (folder, person, set, group, filters): offered again as a scope, and restored when the search is cleared. */
export interface SearchBefore {
  filter: AssetFilter;
  sort: AssetSort;
}

interface BrowseState {
  filter: AssetFilter;
  sort: AssetSort;
  /** Committed search text; empty means no search. */
  search: string;
  /** Order of search results (newest first by default). Names-only searches use `sort` like any list. */
  searchSort: SearchSort;
  /** Also list photos found only by a weak match of meaning. Off for every new search. */
  includeWeak: boolean;
  /** The selection from before the search; null when there was none (or no search). */
  before: SearchBefore | null;
  /** People fixed by choosing one for an unclear name: part of the search, not a limit of it. */
  picked: number[];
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
  /** Show this person's photos only (`image`) or confirmed videos only (`video`): the same reset as `showPerson`, with that kind. */
  showPersonKind: (id: number, kind: 'image' | 'video') => void;
  /** Show the videos in which this person is only probable (a guess), with the confirmed ones: the same reset as `showPerson`. */
  showPersonGuesses: (id: number) => void;
  /** Videos in which all these people (each entry: one of its persons) are at least probable. */
  showPeopleGuesses: (groups: number[][]) => void;
  /** Show the photos with all of these people (at most 20): the same reset as `showPerson`. */
  showPeople: (ids: number[]) => void;
  /** Show the photos of one group of unnamed faces, the same way. `count` (faces) is for the chip. */
  showGroup: (id: number, count?: number) => void;
  /** The shown (or offered) group is gone (rebuilt): drop it, with a short message when `notify`. A search stays; otherwise all photos are shown. */
  dropGroup: (notify: boolean) => void;
  showAll: () => void;
  clearFilters: () => void;
  setSort: (sort: AssetSort) => void;
  /** Commit a new search text: it covers all photos; the old selection becomes the offered scope. The same text changes nothing. */
  setSearch: (text: string) => void;
  /** Fix one person for an unclear name and search for the rest; the filter and the scope stay. */
  pickPerson: (personId: number, rest: string) => void;
  /** Run the search inside the selection from before it. */
  searchInScope: () => void;
  /** Drop every limit of the search and keep the search. */
  searchAll: () => void;
  setMode: (mode: BrowseMode) => void;
  openSet: (id: number) => void;
  closeSet: () => void;
}

/** Leaving a search: nothing of it is kept. */
const NO_SEARCH = { search: '', before: null, picked: [] as number[] };

export const useBrowse = create<BrowseState>((set) => ({
  filter: { ...DEFAULT_FILTER },
  sort: 'taken_desc',
  search: '',
  searchSort: 'taken_desc',
  includeWeak: false,
  before: null,
  picked: [],
  setSearchSort: (searchSort) => set({ searchSort }),
  setIncludeWeak: (includeWeak) => set({ includeWeak }),
  mode: 'browse',
  similarTo: null,
  showSimilar: (assetId) => set({ similarTo: assetId, mode: 'similar', ...NO_SEARCH }),
  patchFilter: (patch) =>
    set((s) => {
      const filter = normalizeWithDefault({ ...s.filter, ...patch });
      return { filter, picked: stillPicked(s.picked, filter), mode: 'browse' };
    }),
  unsetFilter: (...keys) =>
    set((s) => {
      const next = { ...s.filter };
      for (const k of keys) delete next[k];
      const filter = normalizeWithDefault(next);
      return { filter, picked: stillPicked(s.picked, filter) };
    }),
  applyView: (filter, sort) =>
    set({ filter: normalizeWithDefault(filter), sort: sort === 'set_order' ? 'taken_desc' : sort, ...NO_SEARCH, mode: 'browse' }),
  chooseFolder: (id, includeSubfolders = true) =>
    set((s) => ({
      filter: freshFilter(s.filter, { folder_id: id, include_subfolders: includeSubfolders }),
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      ...NO_SEARCH,
      mode: 'browse',
      similarTo: null,
    })),
  showPerson: (id) =>
    set((s) => ({
      filter: freshFilter(s.filter, { person_ids: [id] }),
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      ...NO_SEARCH,
      mode: 'browse',
      similarTo: null,
    })),
  showPersonKind: (id, kind) =>
    set((s) => ({
      filter: { ...freshFilter(s.filter, { person_ids: [id] }), media_kind: kind },
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      ...NO_SEARCH,
      mode: 'browse',
      similarTo: null,
    })),
  showPersonGuesses: (id) =>
    set((s) => ({
      filter: { ...freshFilter(s.filter, { person_ids: [id], include_probable_videos: true }), media_kind: 'video' },
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      ...NO_SEARCH,
      mode: 'browse',
      similarTo: null,
    })),
  showPeopleGuesses: (groups) => {
    const clean = groups.map((g) => [...new Set(g)]).filter((g) => g.length > 0).slice(0, 20);
    const single = clean.every((g) => g.length === 1);
    set((s) => ({
      filter: {
        ...freshFilter(s.filter, single ? { person_ids: [...new Set(clean.flat())], include_probable_videos: true } : { person_any: clean, include_probable_videos: true }),
        media_kind: 'video',
      },
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      ...NO_SEARCH,
      mode: 'browse',
      similarTo: null,
    }));
  },
  showPeople: (ids) =>
    set((s) => ({
      filter: freshFilter(s.filter, { person_ids: [...new Set(ids)].slice(0, 20) }),
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      ...NO_SEARCH,
      mode: 'browse',
      similarTo: null,
    })),
  showGroup: (id, count) => {
    if (count !== undefined) rememberGroupCount(id, count);
    set((s) => ({
      filter: freshFilter(s.filter, { face_cluster_id: id }),
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      ...NO_SEARCH,
      mode: 'browse',
      similarTo: null,
    }));
  },
  dropGroup: (notify) => {
    const s = useBrowse.getState();
    const offered = s.before?.filter.face_cluster_id !== undefined;
    if (s.filter.face_cluster_id === undefined && !offered) return;
    if (!s.search) {
      s.showAll();
      if (notify) toast(t('groupShownGone'));
      return;
    }
    // A search stays: only the group leaves it (the active limit and the offered scope).
    set((st) => {
      const filter = { ...st.filter };
      delete filter.face_cluster_id;
      let before = st.before;
      if (before?.filter.face_cluster_id !== undefined) {
        const rest = { ...before.filter };
        delete rest.face_cluster_id;
        before = isNarrowed(rest) ? { ...before, filter: normalizeWithDefault(rest) } : null;
      }
      return { filter: normalizeWithDefault(filter), before };
    });
    if (notify) toast(t('groupGoneInSearch'));
  },
  showAll: () =>
    set((s) => ({
      filter: freshFilter(s.filter),
      sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
      ...NO_SEARCH,
      mode: 'browse',
      similarTo: null,
    })),
  clearFilters: () => set((s) => ({ filter: freshFilter(s.filter, s.filter.set_id ? { set_id: s.filter.set_id } : {}), picked: [], mode: 'browse' })),
  setSort: (sort) => set({ sort }),
  setSearch: (search) =>
    set((s) => {
      // The same text again changes nothing, so a limit the user just chose stays.
      if (search === s.search) return { mode: 'browse' };
      if (!search) {
        // Back to what was shown before the search, when there was something; otherwise the filters stay.
        return s.before
          ? { search: '', filter: s.before.filter, sort: s.before.sort, before: null, picked: [], mode: 'browse', includeWeak: false }
          : { ...NO_SEARCH, mode: 'browse', includeWeak: false };
      }
      const searching = s.search !== '';
      let before = searching ? s.before : null;
      // People picked for an unclear name belong to the old search, not to the selection that is offered.
      const limit = limitFilter(s.filter, s.picked);
      if (s.mode === 'browse' && isNarrowed(limit)) before = { filter: normalizeWithDefault(limit), sort: before?.sort ?? s.sort };
      return {
        search,
        filter: freshFilter(s.filter),
        sort: s.sort === 'set_order' ? 'taken_desc' : s.sort,
        before,
        picked: [],
        mode: 'browse',
        includeWeak: false,
      };
    }),
  pickPerson: (personId, rest) =>
    set((s) => {
      const have = s.filter.person_ids ?? [];
      const fresh = !have.includes(personId);
      const filter = fresh ? normalizeWithDefault({ ...s.filter, person_ids: [...have, personId] }) : s.filter;
      const base = { filter, mode: 'browse' as const, includeWeak: rest === s.search ? s.includeWeak : false };
      // Nothing left to search for: the person is then simply the chosen filter.
      if (!rest) return { ...base, ...NO_SEARCH };
      return { ...base, search: rest, picked: fresh ? [...s.picked, personId] : s.picked };
    }),
  searchInScope: () =>
    set((s) => {
      if (!s.search || !s.before) return {};
      const ids = [...new Set([...(s.before.filter.person_ids ?? []), ...s.picked])];
      const filter = normalizeWithDefault({ ...s.before.filter, ...(ids.length > 0 ? { person_ids: ids.slice(0, 20) } : {}) });
      return { filter, mode: 'browse' };
    }),
  searchAll: () =>
    set((s) => {
      if (!s.search) return {};
      const lim = limitFilter(s.filter, s.picked);
      const before = s.before ?? (isNarrowed(lim) ? { filter: lim, sort: s.sort } : null);
      return { filter: normalizeWithDefault(freshFilter(s.filter, s.picked.length > 0 ? { person_ids: s.picked } : {})), before, mode: 'browse' };
    }),
  setMode: (mode) => set({ mode, ...NO_SEARCH }),
  openSet: (id) => set((s) => ({ filter: freshFilter(s.filter, { set_id: id }), sort: 'set_order', ...NO_SEARCH, mode: 'browse' })),
  closeSet: () =>
    set((s) => {
      const next = { ...s.filter };
      delete next.set_id;
      return { filter: next, sort: s.sort === 'set_order' ? 'taken_desc' : s.sort };
    }),
}));

function stillPicked(picked: number[], filter: AssetFilter): number[] {
  const have = filter.person_ids ?? [];
  const keep = picked.filter((id) => have.includes(id));
  return keep.length === picked.length ? picked : keep;
}

function normalizeWithDefault(filter: AssetFilter): AssetFilter {
  const clean = normalizeFilter(filter);
  return { versions: 'latest', ...clean };
}

/** Back to the start: all photos, no search or filter. Used when the account changes or ends. */
export function resetBrowse(): void {
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', ...NO_SEARCH, searchSort: 'taken_desc', includeWeak: false, mode: 'browse', similarTo: null });
}
