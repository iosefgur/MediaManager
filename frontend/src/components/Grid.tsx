import { useVirtualizer } from '@tanstack/react-virtual';
import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';

import type { AssetSummary } from '../api/types';
import { thumbs } from '../data/images';
import { duplicateFiles } from '../data/queries';
import { t } from '../i18n/strings';
import { formatDay } from '../lib/format';
import { buildRows, columnsFor, dayOf, moveVertical, rowIndexOf, type Row } from '../lib/gridRows';
import { anchoredTop, buildJustifiedRows } from '../lib/justified';
import { captureAnchor, restoreAnchor, type Anchor } from '../lib/keepPosition';
import { wheelThumb } from '../lib/thumbSize';
import { isGuess, isVideo, videoWord } from '../lib/video';
import { useGuessPeople } from '../state/guess';
import { setEdges } from '../state/listNav';
import { useSelection } from '../state/selection';
import { setTopDay } from '../state/topDay';
import { Thumb } from './Thumb';

const GAP = 3;
const HEADER_HEIGHT = 40;
/** Left and right padding of the scroll area, as in the style sheet. */
const PAD = 4;

interface Props {
  items: AssetSummary[];
  /** Row height (justified) or cell size (square). */
  cell: number;
  layout: 'justified' | 'square';
  /** Right-click, or the Menu key: where to show the menu and which photo (null: empty space). */
  onContext?: (at: { x: number; y: number }, index: number | null) => void;
  /** The E key. */
  onEdit?: (index: number) => void;
  grouped: boolean;
  loading: boolean;
  hasMore: boolean;
  loadMore: () => void;
  /** The loaded photos do not start at the top of the list; photos above are read when the view nears the first one. */
  hasPrev?: boolean;
  loadPrev?: () => void;
  /** Photos were added above the first one: keep what is on screen where it is. */
  prepended?: { tick: number; count: number };
  /** Home and End: return true when the real start or end of the list was asked for (not only the loaded part). */
  onEdge?: (edge: 'top' | 'end', extend: boolean) => boolean;
  onOpen: (index: number) => void;
  /** The play mark of a video tile: open the viewer on it and play in the app. */
  onPlay?: (index: number) => void;
  /** A double-click on a video tile: play it in the outside player. */
  onPlayOutside?: (index: number) => void;
  /** Set order: Alt+arrows and dragging move photos. */
  reorderable?: boolean;
  onMove?: (ids: number[], beforeId: number | null) => void;
  emptyText: string;
  showCopies?: boolean;
  /** Ctrl+wheel asks for another thumbnail size. */
  onCellChange?: (cell: number) => void;
  /** Shown next to the scroll bar (the date strip). */
  strip?: React.ReactNode;
  /** Lets the page read and set the scroll position (for the navigation history). */
  apiRef?: React.MutableRefObject<GridApi | null>;
}

export interface GridApi {
  getScroll: () => number;
  setScroll: (top: number) => void;
  /** True when the list is long enough to scroll to `top`. */
  canReach: (top: number) => boolean;
  /** Bring the photo at `index` into view; false if it is not loaded. */
  scrollToIndex: (index: number, align?: 'auto' | 'start' | 'center') => boolean;
  /** Bring the photo with this id into view (by its place now, not an old index); false if it is not loaded. */
  scrollToId: (assetId: number, align?: 'auto' | 'start' | 'center') => boolean;
  /** The photo's cell is drawn and inside the visible part of the grid. */
  isVisible: (assetId: number) => boolean;
  /** Scroll by almost one screen. */
  page: (direction: 1 | -1) => void;
}

const Cell = memo(function Cell(props: {
  asset: AssetSummary;
  index: number;
  width: number;
  height: number;
  square: boolean;
  selected: boolean;
  active: boolean;
  copies?: number;
  draggable: boolean;
}) {
  const { asset, width, height, selected, active, copies } = props;
  const label = asset.taken_at ? asset.taken_at.slice(0, 10) : t('undatedGroup');
  const guess = useGuessPeople((s) => isGuess(asset, s.ids));
  return (
    <div
      id={`cell-${asset.id}`}
      data-testid="grid-cell"
      data-asset-id={asset.id}
      role="option"
      aria-selected={selected}
      aria-label={`${t('gridLabel')} ${label}${isVideo(asset) ? `, ${videoWord(asset)}` : ''}${guess ? `, ${t('guessTile')}` : ''}${asset.is_favourite ? `, ${t('favourite')}` : ''}${asset.rating ? `, ${t('rateStars', { count: asset.rating })}` : ''}`}
      className={`cell${isVideo(asset) ? ' video' : ''}${props.square ? ' square' : ''}${width < 80 ? ' narrow' : ''}${width < 110 && height < 60 ? ' crowded' : ''}${copies ? ' has-copies' : ''}${selected ? ' selected' : ''}${active ? ' active' : ''}`}
      style={{ width, height }}
      data-index={props.index}
      draggable={props.draggable}
    >
      <Thumb asset={asset} guess={guess} />
      {/* Shown on hover and when selected, and for the keyboard cursor; see the style sheet. */}
      <div className="cell-over" aria-hidden="true">
        <span className="cell-check" data-select="1">{selected ? '✓' : ''}</span>
        <span className="cell-info" dir="auto">
          <span className="cell-date">{label}</span>
          {asset.is_favourite && <span className="badge fav">♥</span>}
          {asset.rating ? <span className="badge rate">{'★'.repeat(asset.rating)}</span> : null}
        </span>
      </div>
      {copies ? <span className="badge copies" data-testid="copies-badge">{t('duplicateFiles', { count: copies })}</span> : null}
    </div>
  );
});

export function Grid(props: Props) {
  const { items, cell, layout, grouped, loading, hasMore, loadMore, hasPrev = false, loadPrev, prepended, onEdge, onOpen, onPlay, onPlayOutside, reorderable, onMove, emptyText, showCopies, onCellChange, apiRef, onContext, onEdit, strip } = props;
  const scroller = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(900);
  const square = layout === 'square';
  const ids = useSelection((s) => s.ids);
  const cursor = useSelection((s) => s.cursor);

  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setWidth(el.clientWidth - PAD * 2));
    ro.observe(el);
    setWidth(el.clientWidth - PAD * 2);
    return () => ro.disconnect();
  }, []);

  const columns = square ? columnsFor(width, cell, GAP) : 1;
  // Square grid: stretch cells slightly so rows fill the width.
  const size = square ? Math.floor((width - GAP * (columns - 1)) / columns) : cell;
  const rows = useMemo(
    () => (square ? buildRows(items, columns, grouped) : buildJustifiedRows(items, width, cell, GAP, grouped)),
    [items, columns, grouped, square, width, cell],
  );

  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scroller.current,
    estimateSize: (i) => {
      const r = rows[i];
      return r?.kind === 'header' ? HEADER_HEIGHT : (r?.kind === 'photos' && r.height ? r.height : size) + GAP;
    },
    overscan: 4,
    getItemKey: (i) => rows[i]?.key ?? i,
  });
  useEffect(() => virtualizer.measure(), [size, rows, virtualizer]);

  // The grid's own handles for the page: read and set the scroll position, and bring a photo into view.
  const hasPrevRef = useRef(hasPrev);
  hasPrevRef.current = hasPrev;
  const rowsRef = useRef(rows);
  rowsRef.current = rows;
  const itemsRef = useRef(items);
  itemsRef.current = items;
  useEffect(() => {
    if (!apiRef) return;
    apiRef.current = {
      // A window that does not start at the top of the list has no position that could be restored later.
      getScroll: () => (hasPrevRef.current ? 0 : (scroller.current?.scrollTop ?? 0)),
      setScroll: (top) => {
        if (scroller.current) scroller.current.scrollTop = top;
      },
      canReach: (top) => !!scroller.current && scroller.current.scrollHeight - scroller.current.clientHeight >= top,
      scrollToIndex: (index, align = 'auto') => {
        const r = rowIndexOf(rowsRef.current, index);
        if (r < 0) return false;
        if (index === 0 && r <= 1 && align !== 'auto') {
          if (scroller.current) scroller.current.scrollTop = 0;
          return true;
        }
        virtualizer.scrollToIndex(r, { align });
        return true;
      },
      scrollToId: (assetId, align = 'auto') => {
        const index = itemsRef.current.findIndex((i) => i.id === assetId);
        const r = index < 0 ? -1 : rowIndexOf(rowsRef.current, index);
        if (r < 0) return false;
        virtualizer.scrollToIndex(r, { align });
        return true;
      },
      isVisible: (assetId) => {
        const box = scroller.current;
        if (!box) return false;
        if (box.clientHeight === 0) return itemsRef.current.some((i) => i.id === assetId); // no layout (tests): nothing is drawn
        const el = document.getElementById(`cell-${assetId}`);
        if (!el) return false;
        const a = box.getBoundingClientRect();
        const b = el.getBoundingClientRect();
        return b.bottom > a.top && b.top < a.bottom;
      },
      page: (direction) => {
        const el = scroller.current;
        if (el) el.scrollTop += direction * Math.max(60, el.clientHeight - 60);
      },
    };
    return () => {
      apiRef.current = null;
    };
  }, [apiRef, virtualizer]);

  // Ctrl+wheel: another thumbnail size, keeping the row under the pointer where it was.
  const carry = useRef(0);
  const anchor = useRef<{ index: number; offset: number } | null>(null);
  function onWheel(e: React.WheelEvent) {
    if (!e.ctrlKey || !onCellChange) return;
    const next = wheelThumb(cell, e.deltaY, carry.current);
    carry.current = next.carry;
    if (next.size === cell) return;
    const el = (e.target as HTMLElement).closest<HTMLElement>('[data-index]');
    const area = scroller.current!.getBoundingClientRect();
    anchor.current = el ? { index: Number(el.dataset['index']), offset: el.getBoundingClientRect().top - area.top } : null;
    onCellChange(next.size);
  }
  useLayoutEffect(() => {
    const a = anchor.current;
    const el = scroller.current;
    if (!a || !el) return;
    anchor.current = null;
    virtualizer.measure();
    const top = anchoredTop(rows, a.index, a.offset, size, GAP, HEADER_HEIGHT);
    el.scrollTop = top;
    // The list's height only follows after the next render.
    requestAnimationFrame(() => {
      el.scrollTop = top;
    });
    // Only a new cell size should trigger this.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [cell]);

  const virtualItems = virtualizer.getVirtualItems();
  const lastVisible = virtualItems.length ? virtualItems[virtualItems.length - 1]!.index : 0;
  const firstVisible = virtualItems.length ? virtualItems[0]!.index : 0;

  // The day of the first row at the top, for the title. Written to its own store only when the day changes.
  const offset = virtualizer.scrollOffset ?? 0;
  const topItem = virtualItems.find((v) => v.end > offset) ?? virtualItems[0];
  const topRow = topItem ? rows[topItem.index] : undefined;
  const topDay = grouped && topRow ? (topRow.kind === 'header' ? topRow.day : items[topRow.start] ? dayOf(items[topRow.start]!) : null) : null;
  useEffect(() => setTopDay(topDay), [topDay]);
  useEffect(() => () => setTopDay(null), []);

  // Photos added above the first one: put the photo that was at the top of the view back where it was.
  const keep = useRef<Anchor | null>(null);
  const seenTick = useRef(prepended?.tick ?? 0);
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    if (prepended && prepended.tick !== seenTick.current) {
      seenTick.current = prepended.tick;
      const was = keep.current;
      const top = was ? restoreAnchor(rows, items, was, size, GAP, HEADER_HEIGHT) : null;
      if (top !== null) {
        el.scrollTop = top;
        // The height of the list follows after the next render.
        requestAnimationFrame(() => {
          el.scrollTop = top;
        });
      }
    }
    // Only a window that can grow upwards needs an anchor.
    keep.current = hasPrev ? captureAnchor(rows, items, el.scrollTop, size, GAP, HEADER_HEIGHT) : null;
  });

  // Where the view is, for the title bar's buttons.
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    setEdges(offset <= 1 && !hasPrev, !hasMore && offset + el.clientHeight >= el.scrollHeight - 2);
  }, [offset, hasPrev, hasMore, rows]);
  useEffect(() => () => setEdges(true, true), []);

  // Near the first loaded photo with more above: read the page before it.
  useEffect(() => {
    if (hasPrev && !loading && loadPrev && rows.length > 0 && firstVisible <= 3) loadPrev();
  }, [hasPrev, loading, loadPrev, rows.length, firstVisible]);

  // Thumbnails about one screen ahead in the direction of scrolling are fetched quietly, behind
  // everything on screen, and dropped when the person scrolls elsewhere.
  const ahead = useRef(new Map<number, () => void>());
  const lastTop = useRef(0);
  const direction = useRef<1 | -1>(1);
  useEffect(() => {
    const el = scroller.current;
    if (!el || rows.length === 0) return;
    if (Math.abs(el.scrollTop - lastTop.current) > 2) {
      direction.current = el.scrollTop > lastTop.current ? 1 : -1;
      lastTop.current = el.scrollTop;
    }
    const want = new Map<number, AssetSummary>();
    let budget = el.clientHeight;
    for (let r = direction.current === 1 ? lastVisible + 1 : firstVisible - 1; r >= 0 && r < rows.length && budget > 0; r += direction.current) {
      const row = rows[r]!;
      if (row.kind === 'header') {
        budget -= HEADER_HEIGHT;
        continue;
      }
      budget -= (row.height ?? size) + GAP;
      for (let i = row.start; i < row.start + row.count; i++) {
        const a = items[i];
        if (a && a.previews_ready && !a.read_error) want.set(a.id, a);
      }
    }
    for (const [id, cancel] of ahead.current) {
      if (!want.has(id)) {
        cancel();
        ahead.current.delete(id);
      }
    }
    for (const [id, a] of want) {
      if (ahead.current.has(id) || thumbs.cached(id, a.edit_version)) continue;
      ahead.current.set(id, thumbs.request(id, a.edit_version, () => undefined, true));
    }
  }, [firstVisible, lastVisible, rows, items, size]);
  useEffect(() => {
    const all = ahead.current;
    return () => {
      all.forEach((cancel) => cancel());
      all.clear();
    };
  }, []);
  useEffect(() => {
    if (hasMore && !loading && rows.length > 0 && lastVisible >= rows.length - 4) loadMore();
  }, [hasMore, loading, rows.length, lastVisible, loadMore]);
  // A short first page may not fill the screen.
  useEffect(() => {
    if (hasMore && !loading && rows.length === 0) loadMore();
  }, [hasMore, loading, rows.length, loadMore]);

  const move = useCallback(
    (to: number, extend: boolean) => {
      if (items.length === 0) return;
      const index = Math.max(0, Math.min(items.length - 1, to));
      const sel = useSelection.getState();
      if (extend) sel.range(items.map((i) => i.id), index);
      else sel.only(items[index]!.id, index);
      const r = rowIndexOf(rows, index);
      if (r >= 0) virtualizer.scrollToIndex(r, { align: 'auto' });
    },
    [items, rows, virtualizer],
  );

  function onKeyDown(e: React.KeyboardEvent) {
    // Alt+Up and Alt+Down choose another folder (handled by the window).
    if (e.altKey && (e.key === 'ArrowUp' || e.key === 'ArrowDown')) return;
    const sel = useSelection.getState();
    const at = Math.min(sel.cursor, Math.max(0, items.length - 1));
    const perPage = square ? Math.max(1, Math.floor((scroller.current?.clientHeight ?? 600) / (size + GAP))) * columns : Math.max(1, Math.round((scroller.current?.clientHeight ?? 600) / (cell + GAP)) * Math.max(1, Math.round(width / (cell * 1.5))));
    // Right-to-left layouts mirror the left and right arrows.
    const rtl = getComputedStyle(scroller.current!).direction === 'rtl';
    const step = (d: 1 | -1) => (rtl ? -d : d);
    // Without a selection Alt+arrows are Back and Forward, handled by the page.
    if (e.altKey && (e.key === 'ArrowLeft' || e.key === 'ArrowRight') && !(reorderable && sel.ids.size > 0)) return;
    if (e.altKey && reorderable && sel.ids.size > 0 && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) {
      e.preventDefault();
      const selected = items.filter((i) => sel.ids.has(i.id));
      if (selected.length === 0) return;
      const direction = e.key === 'ArrowLeft' ? step(-1) : step(1);
      const first = items.findIndex((i) => i.id === selected[0]!.id);
      const lastIdx = items.findIndex((i) => i.id === selected[selected.length - 1]!.id);
      if (direction < 0) {
        const before = items[first - 1];
        if (before) onMove?.(selected.map((i) => i.id), before.id);
      } else {
        const after = items[lastIdx + 1];
        if (after) onMove?.(selected.map((i) => i.id), items[lastIdx + 2]?.id ?? null);
      }
      return;
    }
    switch (e.key) {
      case 'ArrowRight':
        e.preventDefault();
        move(at + step(1), e.shiftKey);
        break;
      case 'ArrowLeft':
        e.preventDefault();
        move(at + step(-1), e.shiftKey);
        break;
      case 'ArrowDown':
        e.preventDefault();
        move(moveVertical(rows, at, 1, GAP), e.shiftKey);
        break;
      case 'ArrowUp':
        e.preventDefault();
        move(moveVertical(rows, at, -1, GAP), e.shiftKey);
        break;
      case 'Home':
        e.preventDefault();
        if (!onEdge?.('top', e.shiftKey)) move(0, e.shiftKey);
        break;
      case 'End':
        e.preventDefault();
        if (!onEdge?.('end', e.shiftKey)) move(items.length - 1, e.shiftKey);
        break;
      case 'PageDown':
        e.preventDefault();
        move(at + perPage, e.shiftKey);
        break;
      case 'PageUp':
        e.preventDefault();
        move(at - perPage, e.shiftKey);
        break;
      case 'Enter':
        e.preventDefault();
        if (items[at]) onOpen(at);
        break;
      case ' ':
        e.preventDefault();
        if (items[at]) sel.toggle(items[at]!.id, at);
        break;
      case 'ContextMenu':
        e.preventDefault();
        contextAt(at);
        break;
      case 'F10':
        if (e.shiftKey) {
          e.preventDefault();
          contextAt(at);
        }
        break;
      case 'e':
      case 'E':
        if (!e.ctrlKey && !e.metaKey && !e.altKey && items[at]) {
          e.preventDefault();
          onEdit?.(at);
        }
        break;
      case 'a':
      case 'A':
        if (e.ctrlKey || e.metaKey) {
          e.preventDefault();
          sel.selectAll(items.map((i) => i.id));
        }
        break;
      case 'Escape':
        // With a selection Esc only clears it; otherwise it reaches the window (leaves full screen).
        if (sel.ids.size > 0) {
          sel.clear();
          e.stopPropagation();
        }
        break;
      default:
    }
  }

  function onPointer(e: React.MouseEvent) {
    const el = (e.target as HTMLElement).closest<HTMLElement>('[data-index]');
    if (!el) return;
    const index = Number(el.dataset['index']);
    const asset = items[index];
    if (!asset) return;
    const sel = useSelection.getState();
    // The play mark of a video selects it and plays it in the app.
    if (onPlay && isVideo(asset) && (e.target as HTMLElement).closest('[data-play]') && !e.ctrlKey && !e.metaKey && !e.shiftKey) {
      sel.only(asset.id, index);
      onPlay(index);
      return;
    }
    // The little check box in the corner toggles this photo without touching the others.
    if ((e.target as HTMLElement).closest('[data-select]') || e.ctrlKey || e.metaKey) sel.toggle(asset.id, index);
    else if (e.shiftKey) sel.range(items.map((i) => i.id), index);
    else sel.only(asset.id, index);
  }

  function contextAt(index: number) {
    const el = document.getElementById(`cell-${items[index]?.id}`);
    const r = (el ?? scroller.current)?.getBoundingClientRect();
    if (r) onContext?.({ x: r.left + Math.min(r.width / 2, 60), y: r.top + Math.min(r.height / 2, 60) }, items[index] ? index : null);
  }

  function onContextMenu(e: React.MouseEvent) {
    if (!onContext) return;
    e.preventDefault();
    const el = (e.target as HTMLElement).closest<HTMLElement>('[data-index]');
    const index = el ? Number(el.dataset['index']) : null;
    const asset = index === null ? undefined : items[index];
    if (asset && index !== null) {
      // A right-click on a photo outside the selection selects just that photo.
      const sel = useSelection.getState();
      if (!sel.ids.has(asset.id)) sel.only(asset.id, index);
      else sel.setCursor(index);
    }
    onContext({ x: e.clientX, y: e.clientY }, asset ? index : null);
  }

  function onDouble(e: React.MouseEvent) {
    const el = (e.target as HTMLElement).closest<HTMLElement>('[data-index]');
    if (!el) return;
    const index = Number(el.dataset['index']);
    // A video plays in the outside player; a photo opens in the viewer.
    if (onPlayOutside && isVideo(items[index])) onPlayOutside(index);
    else onOpen(index);
  }

  const dragIds = useRef<number[]>([]);
  function onDragStart(e: React.DragEvent) {
    const el = (e.target as HTMLElement).closest<HTMLElement>('[data-index]');
    const asset = el ? items[Number(el.dataset['index'])] : undefined;
    if (!asset) return;
    const sel = useSelection.getState();
    dragIds.current = sel.ids.has(asset.id) ? items.filter((i) => sel.ids.has(i.id)).map((i) => i.id) : [asset.id];
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', String(asset.id));
  }
  function onDrop(e: React.DragEvent) {
    const el = (e.target as HTMLElement).closest<HTMLElement>('[data-index]');
    const target = el ? items[Number(el.dataset['index'])] : undefined;
    if (!target || dragIds.current.length === 0 || dragIds.current.includes(target.id)) return;
    e.preventDefault();
    onMove?.(dragIds.current, target.id);
    dragIds.current = [];
  }

  const activeId = items[Math.min(cursor, items.length - 1)]?.id;

  return (
    <div className="grid-wrap" data-layout={layout}>
      {items.length === 0 && !loading && <p className="empty" dir="auto">{emptyText}</p>}
      {/* The listbox is the single tab stop; the arrow keys move inside it. */}
      <div
        ref={scroller}
        className="grid-scroll"
        data-testid="grid"
        onWheel={onWheel}
        role="listbox"
        aria-multiselectable="true"
        aria-label={t('gridLabel')}
        aria-activedescendant={activeId ? `cell-${activeId}` : undefined}
        tabIndex={0}
        onKeyDown={onKeyDown}
        onClick={onPointer}
        onDoubleClick={onDouble}
        onContextMenu={onContextMenu}
        onDragStart={reorderable ? onDragStart : undefined}
        onDragOver={reorderable ? (e) => e.preventDefault() : undefined}
        onDrop={reorderable ? onDrop : undefined}
      >
        <div style={{ height: virtualizer.getTotalSize(), position: 'relative' }}>
          {virtualItems.map((v) => {
            const row = rows[v.index] as Row | undefined;
            if (!row) return null;
            return (
              <div
                key={v.key}
                className={row.kind === 'header' ? 'row-header' : 'row-photos'}
                style={{ position: 'absolute', insetBlockStart: 0, insetInlineStart: 0, width: '100%', height: v.size, transform: `translateY(${v.start}px)` }}
              >
                {row.kind === 'header' ? (
                  <h3 role="presentation">{formatDay(row.day)}</h3>
                ) : (
                  Array.from({ length: row.count }, (_, k) => {
                    const index = row.start + k;
                    const asset = items[index]!;
                    return (
                      <Cell
                        key={asset.id}
                        asset={asset}
                        index={index}
                        width={row.widths?.[k] ?? size}
                        height={row.height ?? size}
                        square={square}
                        selected={ids.has(asset.id)}
                        active={asset.id === activeId}
                        copies={showCopies ? duplicateFiles.get(asset.id) : undefined}
                        draggable={!!reorderable}
                      />
                    );
                  })
                )}
              </div>
            );
          })}
        </div>
        {hasMore && loading && items.length > 0 && <p className="loading-more">{t('loadMore')}</p>}
      </div>
      {strip}
    </div>
  );
}
