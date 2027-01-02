import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { api, call } from '../api/client';
import { errorMessage } from '../api/errors';
import type { AssetSort, AssetSummary } from '../api/types';
import { browsePage, duplicatesPage, searchPage, similarPage, waitingPage, type SearchInfo } from '../data/queries';
import { useGroupGuard } from '../data/groupGuard';
import { usePager } from '../data/pager';
import { setGuessPeople } from '../state/guess';
import { useSearchRead } from '../data/searchRead';
import { useTimeline } from '../data/timeline';
import { usePersonNames } from '../data/personNames';
import { joinNames } from '../lib/peopleText';
import { t, type StringKey } from '../i18n/strings';
import { DEFAULT_FILTER, filterKey } from '../lib/filter';
import { countInfo, countText, listMedia, type CountInfo } from '../lib/listCount';
import { limitOf } from '../lib/searchScope';
import { clampThumb } from '../lib/thumbSize';
import { loadPrefs, savePrefs } from '../platform/prefs';
import { useBrowse } from '../state/browse';
import { useContextMenu, type MenuItem } from '../state/contextMenu';
import { startEdit } from '../state/edit';
import { canChangeFiles } from '../lib/permissions';
import { useSession } from '../state/session';
import { gridApi, useNav } from '../state/nav';
import { listApi, useReveal } from '../state/listNav';
import { revealPhoto, type RevealHost } from '../state/revealRun';
import { onAssetsChanged, useLive } from '../state/events';
import { useSearchPlan } from '../state/searchPlan';
import { useSelection } from '../state/selection';
import { playVideo } from '../state/play';
import { toast, toastError } from '../state/toast';
import { useUi } from '../state/ui';
import { useFolderKeys } from '../state/folderKeys';
import { AddToSetDialog, BulkTagDialog } from './BulkDialogs';
import { editMenuItem } from './editMenu';
import { isVideo } from '../lib/video';
import { DateStrip, type StripTarget } from './DateStrip';
import { FilterBar, SEARCH_SORTS, SORTS, sortDisabledReason } from './FilterBar';
import { FilterChips, useFilterChips } from './FilterChips';
import { FolderTitle } from './FolderTitle';
import { LibraryToolbar } from './LibraryToolbar';
import { Grid } from './Grid';
import { SearchReading } from './SearchReading';
import { SearchScopeBar } from './SearchScope';
import { Slideshow } from './Slideshow';
import { Viewer } from './Viewer';

export function Library() {
  const user = useSession((s) => s.user);
  useFolderKeys();
  const browseState = useBrowse();
  const { filter, sort, search, mode, similarTo, searchSort, includeWeak, picked } = browseState;
  const epoch = useLive((s) => s.epoch);
  const [searchInfo, setSearchInfo] = useState<SearchInfo | null>(null);
  const [cell, setCell] = useState(loadPrefs().thumbSize);
  const showFilters = useUi((s) => s.filtersOpen);
  const setShowFilters = useUi((s) => s.setFilters);
  const layout = useUi((s) => s.layout);
  const filterChips = useFilterChips();
  const filterButton = useRef<HTMLButtonElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  const viewerId = useNav((s) => s.viewerId);
  // The play mark of a video tile opens the viewer with the video already playing.
  const [autoPlay, setAutoPlay] = useState(false);
  const setViewerId = useNav((s) => s.setViewer);
  const pendingScroll = useNav((s) => s.pendingScroll);
  const [playing, setPlaying] = useState<AssetSummary[] | null>(null);
  const [dialog, setDialog] = useState<'tag' | 'set' | null>(null);
  const selected = useSelection((s) => s.ids);
  const returnFocus = useRef<HTMLElement | null>(null);

  const inSet = filter.set_id !== undefined;
  // A search of names only is a normal list like a folder; any other search is a ranked result list.
  const read = useSearchRead(search, mode === 'browse');
  const kind = mode === 'browse' ? read.kind : 'none';
  const listFilter = useMemo(() => (kind === 'names' ? { ...filter, person_any: read.personAny } : filter), [kind, filter, read.personAny]);
  const key = `${mode}|${similarTo ?? ''}|${search}|${kind}|${kind === 'results' ? `${searchSort}|${includeWeak}` : sort}|${filterKey(listFilter)}`;
  const fetchPage = useMemo(
    () =>
      mode === 'similar' && similarTo !== null
        ? similarPage(similarTo)
        : mode === 'duplicates'
        ? duplicatesPage()
        : kind === 'reading'
          ? waitingPage()
          : kind === 'results'
            ? searchPage(search, filter, searchSort, includeWeak, setSearchInfo)
            : browsePage(listFilter, sort),
    // `key` stands for mode, search, sort and filter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [key],
  );
  // Tiles mark a video as a guess when it is listed only because a person of this list is probable in it.
  const guessKey = [...new Set([...(filter.person_ids ?? []), ...(kind === 'names' ? read.personAny.flat() : [])])].sort((a, b) => a - b).join(',');
  useEffect(() => {
    setGuessPeople(guessKey === '' ? [] : guessKey.split(',').map(Number));
    return () => setGuessPeople([]);
  }, [guessKey]);
  const pager = usePager(key, fetchPage, epoch);
  const groupGone = useGroupGuard(pager.error);
  const { patch, items } = pager;
  const pagerRef = useRef(pager);
  pagerRef.current = pager;
  const listSort = kind === 'results' ? searchSort : sort;
  const dateSorted = !inSet && mode === 'browse' && kind !== 'reading' && (listSort === 'taken_desc' || listSort === 'taken_asc');
  const withTotal = mode === 'browse' && (kind === 'none' || kind === 'names');
  const timeline = useTimeline(listFilter, withTotal, epoch);
  useEffect(() => {
    useSearchPlan.setState({ kind });
    return () => useSearchPlan.setState({ kind: 'none' });
  }, [kind]);
  // Several people and nothing else asked: an empty list means they are never together.
  const onlyPeople = mode === 'browse' && !search && (filter.person_ids?.length ?? 0) >= 2 && filterKey({ ...filter, media_kind: undefined }) === filterKey({ ...DEFAULT_FILTER, media_kind: undefined, person_ids: filter.person_ids });
  const togetherNames = usePersonNames(filter.person_ids ?? []);
  const searchLimited = !!search && mode === 'browse' && limitOf(filter, picked) !== null;
  const media = listMedia(filter.media_kind);
  const emptyText = onlyPeople
    ? t(media === 'video' ? 'searchNeverTogetherVideos' : media === 'both' ? 'searchNeverTogetherMixed' : 'searchNeverTogether', { names: joinNames((filter.person_ids ?? []).map(togetherNames)) })
    : searchLimited
      ? t(media === 'video' ? 'noVideosLimited' : media === 'both' ? 'noPhotosOrVideosLimited' : 'noPhotosLimited')
      : t(media === 'video' ? 'noVideos' : media === 'both' ? 'noPhotosOrVideos' : 'noPhotos');
  // The count of a ranked list belongs to the answer on screen: while a new answer (another limit, filter or sort) is
  // on its way and the list is empty, the count of the old answer would sit above nothing.
  const foundInfo = kind === 'results' && searchInfo?.query === search && (pager.ready || items.length > 0) ? searchInfo : null;
  // Videos among the found: known for "Videos only", and when the whole answer is on screen.
  const foundVideos = (total: number): { videos?: number } =>
    filter.media_kind === 'video' ? { videos: total } : pager.ready && items.length === total ? { videos: items.filter(isVideo).length } : {};
  const count: CountInfo | null =
    kind === 'results'
      ? foundInfo
        ? { kind: 'found', n: foundInfo.total, min: foundInfo.totalIsMinimum, shown: foundInfo.count, ...foundVideos(foundInfo.total), ...(media ? { media } : {}) }
        : { kind: 'unknown' }
      : kind === 'reading'
        ? { kind: 'unknown' }
        : countInfo({ mode, search: false, total: timeline?.total ?? null, videos: timeline?.videos ?? null, media, loaded: items.length, more: pager.hasMore });
  // Videos that have all the named people only as guesses: the list above never counts them.
  const guessesAsked = kind === 'names' && mode === 'browse' && filter.media_kind !== 'image' && read.personAny.length > 0;
  const probableTl = useTimeline({ ...listFilter, media_kind: 'video', include_probable_videos: true }, guessesAsked, epoch);
  const confirmedTl = useTimeline({ ...listFilter, media_kind: 'video' }, guessesAsked, epoch);
  const probableOnly = probableTl && confirmedTl ? Math.max(0, probableTl.total - confirmedTl.total) : null;
  // Videos only: the words are about videos, also when there are none.
  const namesCountText = countText(count);
  const readInfo = kind === 'names' ? read.info : searchInfo;

  useEffect(() => {
    useSelection.getState().clear();
    useSelection.getState().setCursor(0);
    if (!search) setSearchInfo(null);
  }, [key, search]);

  // Photos on screen that changed elsewhere: fetch their summaries again, in one go.
  const pending = useRef(new Set<number>());
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const itemsRef = useRef(items);
  itemsRef.current = items;
  useEffect(() => {
    const off = onAssetsChanged((ids) => {
      const loaded = new Set(itemsRef.current.map((i) => i.id));
      ids.filter((id) => loaded.has(id)).forEach((id) => pending.current.add(id));
      if (pending.current.size === 0 || timer.current) return;
      timer.current = setTimeout(() => {
        const batch = [...pending.current].slice(0, 40);
        pending.current.clear();
        timer.current = undefined;
        batch.forEach((id) => {
          call(api.GET('/assets/{id}', { params: { path: { id } } }))
            .then((d) =>
              patch(id, {
                width: d.width,
                height: d.height,
                taken_at: d.taken_at,
                taken_precision: d.taken_precision,
                edit_version: d.edit_version,
                previews_ready: d.previews_ready,
                read_error: d.read_error,
                is_favourite: d.is_favourite,
                rating: d.rating,
              }),
            )
            .catch(() => undefined);
        });
      }, 400);
    });
    return () => {
      off();
      clearTimeout(timer.current);
      timer.current = undefined;
    };
  }, [patch]);

  const open = useCallback(
    (index: number, andPlay = false) => {
      const asset = itemsRef.current[index];
      if (!asset) return;
      returnFocus.current = document.activeElement as HTMLElement | null;
      const r = document.getElementById(`cell-${asset.id}`)?.getBoundingClientRect();
      useUi.getState().setOpenFrom(r ? { x: r.left, y: r.top, w: r.width, h: r.height } : null);
      setAutoPlay(andPlay && isVideo(asset));
      setViewerId(asset.id);
    },
    [setViewerId],
  );

  const closeViewer = useCallback((lastId: number) => {
    setViewerId(null);
    const index = itemsRef.current.findIndex((i) => i.id === lastId);
    if (index >= 0) useSelection.getState().only(lastId, index);
    setTimeout(() => returnFocus.current?.focus(), 0);
  }, [setViewerId]);

  // Going back in the history: put the grid where it was, once enough photos are loaded.
  useEffect(() => {
    if (pendingScroll === null || pager.loading) return;
    const grid = gridApi.current;
    if (!grid) return;
    if (pendingScroll === 0 || grid.canReach(pendingScroll) || !pager.hasMore) {
      grid.setScroll(pendingScroll);
      useNav.getState().clearPendingScroll();
    } else pager.loadMore();
  }, [pendingScroll, pager, items.length]);

  // Photos were added above the first one: the keyboard cursor and the selection anchor move down with them.
  const prependTick = pager.prepended.tick;
  useEffect(() => {
    if (prependTick > 0) useSelection.getState().shift(pagerRef.current.prepended.count);
  }, [prependTick]);

  // After a jump: select the first or last photo of the new window and show it.
  const focusAfter = useRef<'first' | 'last' | null>(null);
  const [focusTick, setFocusTick] = useState(0);
  const focusOn = useCallback((which: 'first' | 'last') => {
    focusAfter.current = which;
    setFocusTick((n) => n + 1);
  }, []);
  useEffect(() => {
    if (!focusAfter.current || !pager.ready) return;
    const which = focusAfter.current;
    focusAfter.current = null;
    if (items.length === 0) return;
    const index = which === 'first' ? 0 : items.length - 1;
    useSelection.getState().only(items[index]!.id, index);
    gridApi.current?.scrollToIndex(index, which === 'first' ? 'start' : 'auto');
    if (which === 'last') requestAnimationFrame(() => gridApi.current?.scrollToIndex(index, 'auto'));
    // `focusTick` asks for this run.
  }, [focusTick, pager.ready, items]);

  const failJump = useCallback((e: unknown) => {
    toastError(errorMessage(e));
  }, []);

  const goTop = useCallback(async () => {
    const p = pagerRef.current;
    if (p.hasPrev) {
      try {
        if (await p.jump()) focusOn('first');
      } catch (e) {
        failJump(e);
      }
    } else focusOn('first');
  }, [focusOn, failJump]);

  const goEnd = useCallback(async () => {
    const p = pagerRef.current;
    const browse = useBrowse.getState();
    try {
      if (p.hasMore) {
        // Ranked lists have one page; only a browsed list can start at its end.
        if (browse.mode === 'browse' && (!browse.search || useSearchPlan.getState().kind === 'names')) {
          if (await p.jump({ at: 'end' })) focusOn('last');
        } else {
          await p.loadAll();
          focusOn('last');
        }
      } else focusOn('last');
    } catch (e) {
      failJump(e);
    }
  }, [focusOn, failJump]);

  const jumpToDate = useCallback(
    async (target: StripTarget) => {
      try {
        if (await pagerRef.current.jump('period' in target ? { period: target.period } : { at: 'undated' })) focusOn('first');
      } catch (e) {
        failJump(e);
      }
    },
    [focusOn, failJump],
  );

  // What the title bar and the keyboard can ask of the list.
  useEffect(() => {
    listApi.current = {
      top: () => void goTop(),
      end: () => void goEnd(),
      pageUp: () => gridApi.current?.page(-1),
      pageDown: () => gridApi.current?.page(1),
      jumpTo: (target) => void jumpToDate('period' in target ? target : { undated: true }),
      hasPrev: () => pagerRef.current.hasPrev,
      hasMore: () => pagerRef.current.hasMore,
    };
    return () => {
      listApi.current = null;
    };
  }, [goTop, goEnd, jumpToDate]);

  // A face asks to see its photo: one async routine (see `revealPhoto`) shows the list and the photo.
  const request = useReveal((s) => s.request);
  const rendered = useRef<unknown>(null);
  rendered.current = browseState;
  /** The photo a reveal just showed: kept in view while the grid adds photos above it. */
  const pin = useRef<{ id: number; at: number } | null>(null);
  const waiters = useRef(new Set<() => boolean>());
  const alive = useRef(true);
  const revealing = useRef<number | null>(null);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  useEffect(() => {
    const stop = () => {
      pin.current = null;
    };
    document.addEventListener('wheel', stop, { passive: true });
    document.addEventListener('keydown', stop, true);
    document.addEventListener('pointerdown', stop, true);
    return () => {
      document.removeEventListener('pointerdown', stop, true);
      document.removeEventListener('wheel', stop);
      document.removeEventListener('keydown', stop, true);
    };
  }, []);
  // Photos were added above after a reveal: put the revealed photo back in view.
  useEffect(() => {
    const p = pin.current;
    // The pin holds until the user acts (wheel, key, pointer: see above) or another reveal replaces it, however late the photos above arrive.
    if (!p) return;
    if (items.length > 0 && !items.some((i) => i.id === p.id)) {
      pin.current = null;
      return;
    }
    const grid = gridApi.current;
    if (!grid || grid.isVisible(p.id)) return;
    grid.scrollToId(p.id, 'center');
    const raf = requestAnimationFrame(() => {
      if (pin.current === p && !gridApi.current?.isVisible(p.id)) gridApi.current?.scrollToId(p.id, 'center');
    });
    return () => cancelAnimationFrame(raf);
  }, [prependTick, items]);
  // After every render: wake what waits for the window to show something.
  useEffect(() => {
    for (const w of [...waiters.current]) w();
  });
  useEffect(() => {
    if (!request || revealing.current === request.token) return;
    const token = request.token;
    revealing.current = token;
    const cancelled = () => !alive.current || useReveal.getState().request?.token !== token;
    const host: RevealHost = {
      cancelled,
      until: (pred, ms = 5000) =>
        new Promise<boolean>((resolve) => {
          const timer = setTimeout(() => done(false), ms);
          const check = () => {
            if (cancelled()) return done(false);
            if (pred()) return done(true);
            return false;
          };
          const done = (v: boolean) => {
            waiters.current.delete(check);
            clearTimeout(timer);
            resolve(v);
            return true;
          };
          if (check()) return;
          waiters.current.add(check);
        }),
      inSync: () => rendered.current === useBrowse.getState(),
      pagerKey: () => pagerRef.current.key,
      pagerItems: () => itemsRef.current,
      showAt: (k, id) => pagerRef.current.showAt(k, id),
      select: (id, openIt) => {
        const index = itemsRef.current.findIndex((i) => i.id === id);
        if (index < 0) return false;
        useSelection.getState().only(id, index);
        const mine = { id, at: Date.now() };
        pin.current = mine;
        if (openIt || useNav.getState().viewerId !== null) open(index);
        // The grid may still add photos above (loadPrev) or measure rows: scroll by id until the cell is drawn and stays in view.
        void (async () => {
          let steady = 0;
          for (let i = 0; i < 90 && steady < 4 && pin.current === mine && alive.current; i++) {
            const grid = gridApi.current;
            if (!grid) return;
            if (grid.isVisible(id) && i > 0) steady++;
            else {
              steady = 0;
              grid.scrollToId(id, 'center');
            }
            await new Promise<void>((r) => requestAnimationFrame(() => r()));
          }
        })();
        return true;
      },
      single: (id) => {
        useUi.getState().setOpenFrom(null);
        useSelection.getState().only(id, 0);
        setViewerId(id);
      },
    };
    void revealPhoto(request, host)
      .catch((e) => toastError(errorMessage(e)))
      .finally(() => {
        useReveal.getState().clear(token);
        if (revealing.current === token) revealing.current = null;
      });
  }, [request, open, setViewerId]);

  async function moveInSet(ids: number[], beforeId: number | null) {
    if (!filter.set_id) return;
    // Show the new order now; the server confirms it.
    const moving = new Set(ids);
    pager.setItems((old) => {
      const moved = old.filter((i) => moving.has(i.id));
      const rest = old.filter((i) => !moving.has(i.id));
      const at = beforeId === null ? rest.length : rest.findIndex((i) => i.id === beforeId);
      return [...rest.slice(0, at < 0 ? rest.length : at), ...moved, ...rest.slice(at < 0 ? rest.length : at)];
    });
    try {
      await call(api.POST('/sets/{id}/items', { params: { path: { id: filter.set_id } }, body: { action: 'move', selection: { asset_ids: ids }, before_asset_id: beforeId } }));
    } catch (e) {
      toastError(errorMessage(e));
      pager.reload();
    }
  }

  async function removeFromSet() {
    if (!filter.set_id) return;
    const ids = [...selected];
    try {
      await call(api.POST('/sets/{id}/items', { params: { path: { id: filter.set_id } }, body: { action: 'remove', selection: { asset_ids: ids.slice(0, 1000) } } }));
      useSelection.getState().clear();
      pager.reload();
    } catch (e) {
      toastError(errorMessage(e));
    }
  }

  const changeCell = useCallback((size: number) => {
    const next = clampThumb(size);
    setCell(next);
    savePrefs({ thumbSize: next });
  }, []);

  const selectedIds = [...selected];

  // The filter panel closes with Esc and with a click outside it.
  useEffect(() => {
    if (!showFilters) return;
    const onDown = (e: MouseEvent) => {
      const el = e.target as Node;
      if (!popover.current?.contains(el) && !filterButton.current?.contains(el) && !(el as HTMLElement).closest?.('.ctx-menu')) setShowFilters(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && popover.current?.contains(document.activeElement)) {
        e.stopPropagation();
        setShowFilters(false);
        filterButton.current?.focus();
      }
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey, true);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey, true);
    };
  }, [showFilters, setShowFilters]);

  const applyState = useCallback(
    async (ids: number[], change: { rating?: number | null; is_favourite?: boolean }) => {
      for (const id of ids.slice(0, 200)) {
        const old = itemsRef.current.find((i) => i.id === id);
        if (!old) continue;
        const next = { rating: old.rating, is_favourite: old.is_favourite, ...change };
        patch(id, next);
        try {
          await call(api.PUT('/assets/{id}/my-state', { params: { path: { id } }, body: next }));
        } catch (e) {
          patch(id, { rating: old.rating, is_favourite: old.is_favourite });
          toastError(errorMessage(e));
          return;
        }
      }
    },
    [patch],
  );

  const play = useCallback(
    (from: number | null) => {
      const list = from !== null ? itemsRef.current.slice(from) : selected.size > 0 ? itemsRef.current.filter((i) => selected.has(i.id)) : itemsRef.current;
      if (list.length > 0) setPlaying(list);
    },
    [selected],
  );

  function contextMenu(at: { x: number; y: number }, index: number | null) {
    const sel = useSelection.getState();
    const target = index === null ? undefined : itemsRef.current[index];
    let menu: MenuItem[];
    if (target && index !== null) {
      const ids = sel.ids.has(target.id) ? [...sel.ids] : [target.id];
      const one = ids.length === 1;
      const allFav = ids.every((id) => itemsRef.current.find((i) => i.id === id)?.is_favourite);
      menu = [
        { id: 'g-open', label: t('menuOpen'), hint: 'Enter', disabled: !one, onSelect: () => open(index) },
        ...(one && isVideo(target) ? [{ id: 'g-play', label: t('videoOpenExternal'), onSelect: () => void playVideo(target.id) }] : []),
        ...(canChangeFiles(user) ? [editMenuItem(one ? target.id : null, isVideo(target))!] : []),
        { id: 'g-sep1', separator: true },
        { id: 'g-similar', label: t('similarPhotos'), hint: isVideo(target) ? t('videoNoSimilar') : one ? undefined : t('reasonOnePhoto'), disabled: !one || isVideo(target), onSelect: () => useBrowse.getState().showSimilar(target.id) },
        { id: 'g-fav', label: t('favourite'), checked: allFav, onSelect: () => void applyState(ids, { is_favourite: !allFav }) },
        {
          id: 'g-rate',
          label: t('rating'),
          submenu: [
            { id: 'g-rate-0', label: t('noRating'), onSelect: () => void applyState(ids, { rating: null }) },
            ...[1, 2, 3, 4, 5].map((n) => ({ id: `g-rate-${n}`, label: '★'.repeat(n), onSelect: () => void applyState(ids, { rating: n }) })),
          ],
        },
        { id: 'g-tag', label: t('tagSelection'), onSelect: () => setDialog('tag') },
        { id: 'g-set', label: t('addToSet'), onSelect: () => setDialog('set') },
        { id: 'g-unset', label: t('removeFromSet'), hint: inSet ? undefined : t('reasonNotInSet'), disabled: !inSet, onSelect: () => void removeFromSet() },
        { id: 'g-sep2', separator: true },
        { id: 'g-play', label: ids.length > 1 ? t('slideshowFromSelection') : t('slideshowFromHere'), onSelect: () => play(ids.length > 1 ? null : index) },
        { id: 'g-all', label: t('selectAll'), hint: 'Ctrl+A', onSelect: () => sel.selectAll(itemsRef.current.map((i) => i.id)) },
        { id: 'g-none', label: t('clearSelection'), hint: 'Esc', disabled: sel.ids.size === 0, onSelect: () => sel.clear() },
      ];
    } else {
      const ui = useUi.getState();
      const sortReason = sortDisabledReason(mode, kind === 'reading' ? search : '');
      menu = [
        { id: 'g-all', label: t('selectAll'), hint: 'Ctrl+A', disabled: itemsRef.current.length === 0, onSelect: () => sel.selectAll(itemsRef.current.map((i) => i.id)) },
        { id: 'g-play', label: t('slideshowFromHere'), disabled: itemsRef.current.length === 0, onSelect: () => play(0) },
        { id: 'g-top', label: t('navTop'), hint: 'Home', disabled: items.length === 0, onSelect: () => void goTop() },
        { id: 'g-end', label: t('navEnd'), hint: 'End', disabled: items.length === 0, onSelect: () => void goEnd() },
        { id: 'g-allphotos', label: t('navAll'), hint: 'Alt+Home', onSelect: () => useBrowse.getState().showAll() },
        { id: 'g-sep1', separator: true },
        {
          id: 'g-sort',
          label: t('sortMenu'),
          hint: sortReason,
          disabled: !!sortReason,
          submenu:
            kind === 'results'
              ? SEARCH_SORTS.map((v) => ({ id: `g-sort-${v}`, label: t(`sort_${v}` as StringKey), checked: searchSort === v, onSelect: () => useBrowse.getState().setSearchSort(v) }))
              : (inSet ? (['set_order', ...SORTS] as AssetSort[]) : SORTS).map((v) => ({ id: `g-sort-${v}`, label: t(`sort_${v}` as StringKey), checked: sort === v, onSelect: () => useBrowse.getState().setSort(v) })),
        },
        { id: 'g-justified', label: t('layoutJustified'), checked: ui.layout === 'justified', onSelect: () => ui.setLayout('justified') },
        { id: 'g-square', label: t('layoutSquare'), checked: ui.layout === 'square', onSelect: () => ui.setLayout('square') },
        { id: 'g-sidebar', label: t('showSidebar'), hint: 'Ctrl+B', checked: ui.sidebarOpen, onSelect: ui.toggleSidebar },
        { id: 'g-filters', label: t('filters'), onSelect: () => ui.setFilters(true) },
        { id: 'g-refresh', label: t('refresh'), onSelect: pager.reload },
      ];
    }
    useContextMenu.getState().open(at, menu);
  }

  return (
    <section className="library" aria-label={t('navLibrary')}>
      <LibraryToolbar
        filterCount={filterChips.length}
        filtersOpen={showFilters}
        onToggleFilters={() => setShowFilters(!showFilters)}
        filterButtonRef={filterButton}
        slideshowSelected={selected.size}
        canSlideshow={items.length > 0}
        onSlideshow={() => setPlaying(selected.size > 0 ? items.filter((i) => selected.has(i.id)) : items)}
        thumb={cell}
        onThumb={changeCell}
      >
        <FilterChips />
      </LibraryToolbar>
      {showFilters && (
        <div className="popover filters-pop" id="filter-popover" ref={popover} data-testid="filter-popover">
          <FilterBar />
        </div>
      )}
      <SearchScopeBar />
      <SearchReading info={readInfo} search={search} kind={kind} countLabel={namesCountText} probableVideos={probableOnly} confirmedVideos={confirmedTl?.total ?? null} empty={kind === 'names' ? pager.ready && items.length === 0 : undefined} includeWeak={includeWeak} />
      {inSet && sort === 'set_order' && <p className="hint pad">{t('reorderHint')}</p>}
      {selected.size > 0 && (
        <div className="selection-bar" role="toolbar" aria-label={t('selected', { count: selected.size })}>
          <strong>{t('selected', { count: selected.size })}</strong>
          <button type="button" onClick={() => setDialog('tag')}>
            {t('tagSelection')}
          </button>
          <button type="button" onClick={() => setDialog('set')}>
            {t('addToSet')}
          </button>
          {inSet && (
            <button type="button" onClick={() => void removeFromSet()}>
              {t('removeFromSet')}
            </button>
          )}
          <button type="button" onClick={() => useSelection.getState().clear()}>
            {t('clearSelection')}
          </button>
        </div>
      )}
      {pager.error && !groupGone ? (
        <div className="error-box" role="alert">
          <p>{errorMessage(pager.error)}</p>
          <button type="button" onClick={pager.reload}>
            {t('retry')}
          </button>
        </div>
      ) : null}
      <FolderTitle count={count} />
      <Grid
        items={items}
        cell={cell}
        layout={layout}
        onContext={contextMenu}
        onEdit={(i) => {
          const a = itemsRef.current[i];
          if (a && isVideo(a)) toast(t('videoNotForEditing'));
          else if (a && canChangeFiles(user)) void startEdit(a.id);
        }}
        grouped={dateSorted}
        loading={pager.loading}
        hasMore={pager.hasMore}
        loadMore={pager.loadMore}
        hasPrev={pager.hasPrev}
        loadPrev={pager.loadPrev}
        prepended={pager.prepended}
        onEdge={(edge) => {
          if (edge === 'top' && pager.hasPrev) void goTop();
          else if (edge === 'end' && pager.hasMore) void goEnd();
          else return false;
          return true;
        }}
        strip={dateSorted && timeline && items.length > 0 ? <DateStrip data={timeline} sort={listSort as AssetSort} onJump={(target) => void jumpToDate(target)} /> : undefined}
        onOpen={open}
        onPlay={(i) => open(i, true)}
        onPlayOutside={(i) => {
          const a = itemsRef.current[i];
          if (a) void playVideo(a.id);
        }}
        reorderable={inSet && sort === 'set_order'}
        onMove={(ids, before) => void moveInSet(ids, before)}
        emptyText={emptyText}
        showCopies={mode === 'duplicates'}
        onCellChange={changeCell}
        apiRef={gridApi}
      />
      {viewerId !== null && (
        <Viewer autoPlay={autoPlay} items={items} startId={viewerId} hasMore={pager.hasMore} loadMore={pager.loadMore} hasPrev={pager.hasPrev} loadPrev={pager.loadPrev} onPatch={patch} onClose={closeViewer} onNavigate={setViewerId} onSlideshow={(i) => play(i)} />
      )}
      {playing && <Slideshow items={playing} onClose={() => setPlaying(null)} />}
      {dialog === 'tag' && <BulkTagDialog ids={selectedIds} onClose={() => setDialog(null)} onDone={pager.reload} />}
      {dialog === 'set' && <AddToSetDialog ids={selectedIds} onClose={() => setDialog(null)} onDone={() => useSelection.getState().clear()} />}
    </section>
  );
}
