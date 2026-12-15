import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import { api, call } from '../api/client';
import { errorMessage } from '../api/errors';
import type { AssetSummary } from '../api/types';
import { browsePage, duplicatesPage, searchPage, similarPage, type SemanticStatus } from '../data/queries';
import { useGroupGuard } from '../data/groupGuard';
import { usePager } from '../data/pager';
import { t, type StringKey } from '../i18n/strings';
import { filterKey } from '../lib/filter';
import { clampThumb } from '../lib/thumbSize';
import { loadPrefs, savePrefs } from '../platform/prefs';
import { useBrowse } from '../state/browse';
import { useContextMenu, type MenuItem } from '../state/contextMenu';
import { startEdit } from '../state/edit';
import { canChangeFiles } from '../lib/permissions';
import { useSession } from '../state/session';
import { gridApi, useNav } from '../state/nav';
import { onAssetsChanged, useLive } from '../state/events';
import { useSelection } from '../state/selection';
import { toastError } from '../state/toast';
import { useUi } from '../state/ui';
import { useFolderKeys } from '../state/folderKeys';
import { AddToSetDialog, BulkTagDialog } from './BulkDialogs';
import { editMenuItem } from './editMenu';
import { FilterBar } from './FilterBar';
import { FilterChips, useFilterChips } from './FilterChips';
import { FolderTitle } from './FolderTitle';
import { LibraryToolbar } from './LibraryToolbar';
import { Grid } from './Grid';
import { Slideshow } from './Slideshow';
import { Viewer } from './Viewer';

export function Library() {
  const user = useSession((s) => s.user);
  useFolderKeys();
  const { filter, sort, search, mode, similarTo } = useBrowse();
  const epoch = useLive((s) => s.epoch);
  const [semantic, setSemantic] = useState<SemanticStatus | null>(null);
  const [cell, setCell] = useState(loadPrefs().thumbSize);
  const showFilters = useUi((s) => s.filtersOpen);
  const setShowFilters = useUi((s) => s.setFilters);
  const layout = useUi((s) => s.layout);
  const filterChips = useFilterChips();
  const filterButton = useRef<HTMLButtonElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  const viewerId = useNav((s) => s.viewerId);
  const setViewerId = useNav((s) => s.setViewer);
  const pendingScroll = useNav((s) => s.pendingScroll);
  const [playing, setPlaying] = useState<AssetSummary[] | null>(null);
  const [dialog, setDialog] = useState<'tag' | 'set' | null>(null);
  const selected = useSelection((s) => s.ids);
  const returnFocus = useRef<HTMLElement | null>(null);

  const inSet = filter.set_id !== undefined;
  const key = `${mode}|${similarTo ?? ''}|${search}|${sort}|${filterKey(filter)}`;
  const fetchPage = useMemo(
    () =>
      mode === 'similar' && similarTo !== null
        ? similarPage(similarTo)
        : mode === 'duplicates'
        ? duplicatesPage()
        : search
          ? searchPage(search, filter, setSemantic)
          : browsePage(filter, sort),
    // `key` stands for mode, search, sort and filter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [key],
  );
  const pager = usePager(key, fetchPage, epoch);
  const groupGone = useGroupGuard(pager.error);
  const { patch, items } = pager;

  useEffect(() => {
    useSelection.getState().clear();
    useSelection.getState().setCursor(0);
    if (!search) setSemantic(null);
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
    (index: number) => {
      const asset = itemsRef.current[index];
      if (!asset) return;
      returnFocus.current = document.activeElement as HTMLElement | null;
      const r = document.getElementById(`cell-${asset.id}`)?.getBoundingClientRect();
      useUi.getState().setOpenFrom(r ? { x: r.left, y: r.top, w: r.width, h: r.height } : null);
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
        ...(canChangeFiles(user) ? [editMenuItem(one ? target.id : null)!] : []),
        { id: 'g-sep1', separator: true },
        ...(one ? [{ id: 'g-similar', label: t('similarPhotos'), onSelect: () => useBrowse.getState().showSimilar(target.id) }] : []),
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
        ...(inSet ? [{ id: 'g-unset', label: t('removeFromSet'), onSelect: () => void removeFromSet() }] : []),
        { id: 'g-sep2', separator: true },
        { id: 'g-play', label: ids.length > 1 ? t('slideshowFromSelection') : t('slideshowFromHere'), onSelect: () => play(ids.length > 1 ? null : index) },
        { id: 'g-all', label: t('selectAll'), hint: 'Ctrl+A', onSelect: () => sel.selectAll(itemsRef.current.map((i) => i.id)) },
        { id: 'g-none', label: t('clearSelection'), hint: 'Esc', disabled: sel.ids.size === 0, onSelect: () => sel.clear() },
      ];
    } else {
      const ui = useUi.getState();
      menu = [
        { id: 'g-all', label: t('selectAll'), hint: 'Ctrl+A', disabled: itemsRef.current.length === 0, onSelect: () => sel.selectAll(itemsRef.current.map((i) => i.id)) },
        { id: 'g-play', label: t('slideshowFromHere'), disabled: itemsRef.current.length === 0, onSelect: () => play(0) },
        { id: 'g-sep1', separator: true },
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
        count={items.length}
        more={pager.hasMore}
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
      {semantic && semantic !== 'used' && (
        <p className="banner" role="status">
          {t(`semantic_${semantic}` as StringKey)}
        </p>
      )}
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
      <FolderTitle />
      <Grid
        items={items}
        cell={cell}
        layout={layout}
        onContext={contextMenu}
        onEdit={(i) => {
          const a = itemsRef.current[i];
          if (a && canChangeFiles(user)) void startEdit(a.id);
        }}
        grouped={!inSet && !search && mode === 'browse' && (sort === 'taken_desc' || sort === 'taken_asc')}
        loading={pager.loading}
        hasMore={pager.hasMore}
        loadMore={pager.loadMore}
        onOpen={open}
        reorderable={inSet && sort === 'set_order'}
        onMove={(ids, before) => void moveInSet(ids, before)}
        emptyText={t('noPhotos')}
        showCopies={mode === 'duplicates'}
        onCellChange={changeCell}
        apiRef={gridApi}
      />
      {viewerId !== null && (
        <Viewer items={items} startId={viewerId} hasMore={pager.hasMore} loadMore={pager.loadMore} onPatch={patch} onClose={closeViewer} onNavigate={setViewerId} onSlideshow={(i) => play(i)} />
      )}
      {playing && <Slideshow items={playing} onClose={() => setPlaying(null)} />}
      {dialog === 'tag' && <BulkTagDialog ids={selectedIds} onClose={() => setDialog(null)} onDone={pager.reload} />}
      {dialog === 'set' && <AddToSetDialog ids={selectedIds} onClose={() => setDialog(null)} onDone={() => useSelection.getState().clear()} />}
    </section>
  );
}
