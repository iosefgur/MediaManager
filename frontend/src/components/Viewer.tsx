import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';

import { api, call } from '../api/client';
import { ApiError, errorMessage, isAbort } from '../api/errors';
import type { AssetDetail, AssetSummary } from '../api/types';
import { ensureDecoded, isDecoded } from '../data/decode';
import { thumbs } from '../data/images';
import { loadViewerImage } from '../data/previews';
import { logMetric } from '../lib/metrics';
import { t, type StringKey } from '../i18n/strings';
import type { ThumbResult } from '../lib/thumbs';
import { showMenu, showMenuAt, useContextMenu, type MenuItem } from '../state/contextMenu';
import { useBrowse } from '../state/browse';
import { isVideo, videoWord } from '../lib/video';
import { playVideo } from '../state/play';
import { startEdit } from '../state/edit';
import { canChangeFiles } from '../lib/permissions';
import { useSession } from '../state/session';
import { useEditors } from '../state/editors';
import { onAssetsChanged, useLive } from '../state/events';
import { toast, toastError } from '../state/toast';
import { prefersReducedMotion, useUi } from '../state/ui';
import { editMenuItem } from './editMenu';
import { Filmstrip } from './Filmstrip';
import { InfoPanel } from './InfoPanel';
import { ZOOM_STEP, FIT_MODES, type FitMode } from '../lib/fit';
import { loadPrefs, savePrefs } from '../platform/prefs';
import { ZoomImage, type ViewInfo, type ZoomApi } from './ZoomImage';
import { PlaybackNotice, VideoPlayer, type PlayerApi } from './VideoPlayer';

const FIT_LABEL: Record<FitMode, { long: StringKey; short: StringKey; key: string }> = {
  window: { long: 'fitWindow', short: 'fitWindowShort', key: 'W' },
  width: { long: 'fitWidth', short: 'fitWidthShort', key: 'D' },
  height: { long: 'fitHeight', short: 'fitHeightShort', key: 'H' },
  fill: { long: 'fitFill', short: 'fitFillShort', key: 'C' },
  actual: { long: 'fitActual', short: 'fitActualShort', key: 'A' },
};
const KEY_MODE: Record<string, FitMode> = { w: 'window', d: 'width', h: 'height', c: 'fill', a: 'actual' };

interface Props {
  items: AssetSummary[];
  startId: number;
  hasMore: boolean;
  loadMore: () => void;
  /** Photos precede the first loaded one; `loadPrev` reads the page before it. */
  hasPrev?: boolean;
  loadPrev?: () => void;
  onPatch: (id: number, patch: Partial<AssetSummary>) => void;
  onClose: (lastId: number) => void;
  /** The photo on screen changed (for the navigation history). */
  onNavigate?: (id: number) => void;
  /** Play a slideshow starting at this photo. */
  onSlideshow?: (startIndex: number) => void;
  /** Start playing the video `startId` in the app at once (the play button of its tile). */
  autoPlay?: boolean;
}

/** True when a key press belongs to a text field. */
function typing(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  return !!el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable);
}

/** The chrome (toolbar, arrows, strip) hides after this long without the pointer moving. */
export const IDLE_MS = 2000;
const ROTATIONS = [0, 90, 180, 270] as const;

export function Viewer({ items, startId, hasMore, loadMore, hasPrev = false, loadPrev, onPatch, onClose, onNavigate, onSlideshow, autoPlay = false }: Props) {
  const canEditFiles = canChangeFiles(useSession((s) => s.user));
  const [id, setId] = useState(startId);
  // The video playing in the app (one at a time). Another photo on screen means it is not playing.
  const [playingId, setPlayingId] = useState<number | null>(autoPlay ? startId : null);
  // A video whose playback copy could not be read just now: shown as failed until the server says otherwise.
  const [playFailed, setPlayFailed] = useState<number | null>(null);
  const player = useRef<PlayerApi | null>(null);
  // Where the video starts when a face of it was clicked (ms); 0 = the beginning.
  const [startMs, setStartMs] = useState(0);
  // Leaving a video stops it: coming back shows the poster with Play, it does not start again by itself.
  useEffect(() => setPlayingId((p) => (p !== null && p !== id ? null : p)), [id]);
  const [detail, setDetail] = useState<AssetDetail | null>(null);
  const [showInfo, setShowInfo] = useState(false);
  const [rotation, setRotation] = useState<0 | 90 | 180 | 270>(0);
  const [awake, setAwake] = useState(true);
  const hovering = useRef(false);
  const idleTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const filmstrip = useUi((s) => s.filmstrip);
  const fullscreen = useUi((s) => s.fullscreen);
  const menuOpen = useContextMenu((s) => s.at !== null);
  // Each loaded picture remembers which photo it is for, so a slow one never shows on the next photo.
  const [imageRec, setImageRec] = useState<{ id: number; r: ThumbResult } | null>(null);
  const [wantFull, setWantFull] = useState(false);
  const [fullRec, setFullRec] = useState<{ id: number; url: string } | null>(null);
  const [shown, setShown] = useState<{ id: number; url: string } | null>(null);
  const started = useRef(performance.now());
  const logged = useRef({ first: false, sharp: false });
  const zoom = useRef<ZoomApi | null>(null);
  // The fit mode belongs to one photo: it is stored with the photo's id, so on the next photo it reads
  // 'window' in the very same render (no flash of the old mode). It is not a saved preference.
  const [fitRec, setFitRec] = useState<{ id: number; mode: FitMode } | null>(null);
  const fitMode: FitMode = fitRec && fitRec.id === id ? fitRec.mode : 'window';
  // Coming back to a photo opens it whole again: the record of the one left is dropped.
  useEffect(() => setFitRec((r) => (r && r.id !== id ? null : r)), [id]);
  // The photo whose details could not be read; the info panel then gives its space back.
  const [detailFailed, setDetailFailed] = useState<number | null>(null);
  const [upscale, setUpscaleState] = useState(() => loadPrefs().fitUpscale);
  const [percent, setPercent] = useState<number | null>(null);
  const tagInput = useRef<HTMLInputElement>(null);
  const root = useRef<HTMLDivElement>(null);
  const bar = useRef<HTMLElement>(null);
  // The stage starts below the top bar, so a fitted photo is never covered by it.
  const [barH, setBarH] = useState(0);
  useLayoutEffect(() => {
    const el = bar.current;
    if (!el) return;
    const read = () => setBarH(el.offsetHeight > 0 ? el.offsetHeight + 20 : 0);
    read();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  // The stage also ends above the filmstrip (its scrollbar included).
  const [filmH, setFilmH] = useState(0);
  useLayoutEffect(() => {
    const el = filmstrip ? root.current?.querySelector<HTMLElement>('[data-testid="filmstrip"]') : null;
    if (!el) {
      setFilmH(0);
      return;
    }
    const read = () => setFilmH(el.offsetHeight);
    read();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, [filmstrip]);
  const lastIndex = useRef(Math.max(0, items.findIndex((i) => i.id === startId)));
  const epoch = useLive((s) => s.epoch);
  const [reloadDetail, setReloadDetail] = useState(0);

  // The history can open another photo while the viewer is up; and the history hears about each step.
  useEffect(() => setId(startId), [startId]);
  useEffect(() => onNavigate?.(id), [id, onNavigate]);

  const chooseFit = useCallback((mode: FitMode) => {
    setFitRec({ id, mode });
    zoom.current?.fit();
  }, [id]);
  const toggleUpscale = useCallback(() => {
    setUpscaleState((v) => {
      savePrefs({ fitUpscale: !v });
      return !v;
    });
    zoom.current?.fit();
  }, []);

    // Turning the view is per photo.
  useEffect(() => setRotation(0), [id]);

  const wake = useCallback(() => {
    setAwake(true);
    clearTimeout(idleTimer.current);
    idleTimer.current = setTimeout(() => {
      if (!hovering.current) setAwake(false);
    }, IDLE_MS);
  }, []);
  useEffect(() => {
    wake();
    return () => clearTimeout(idleTimer.current);
  }, [wake]);

  const rotate = useCallback((d: 1 | -1) => {
    setRotation((r) => ROTATIONS[(ROTATIONS.indexOf(r) + d + 4) % 4]!);
  }, []);

  // Opening: grow from where the thumbnail was, unless the person prefers less motion.
  useEffect(() => {
    const from = useUi.getState().openFrom;
    useUi.getState().setOpenFrom(null);
    const el = root.current;
    if (!from || !el || prefersReducedMotion() || typeof el.animate !== 'function') return;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const scale = Math.max(0.05, Math.min(1, Math.max(from.w / vw, from.h / vh)));
    const dx = from.x + from.w / 2 - vw / 2;
    const dy = from.y + from.h / 2 - vh / 2;
    el.animate(
      [
        { transform: `translate(${dx}px, ${dy}px) scale(${scale})`, opacity: 0.2 },
        { transform: 'none', opacity: 1 },
      ],
      { duration: 220, easing: 'cubic-bezier(0.2, 0, 0, 1)' },
    );
  }, []);

  const image = imageRec && imageRec.id === id ? imageRec.r : null;
  const fullUrl = fullRec && fullRec.id === id ? fullRec.url : null;
  // The start of a photo's timings is the moment it became the current one (the key press).
  useEffect(() => {
    started.current = performance.now();
    logged.current = { first: false, sharp: false };
  }, [id]);

  const found = items.findIndex((i) => i.id === id);
  if (found >= 0) lastIndex.current = found;
  const index = lastIndex.current;
  const summary = items[found] ?? detail ?? undefined;
  const version = summary?.edit_version ?? 0;
  const video = isVideo(summary);
  // The detail is fetched again on every change, so it knows the copy's state before the list does.
  const playback = detail && detail.id === id ? detail.playback : summary?.playback;
  const copy: 'ready' | 'pending' | 'failed' = playFailed === id || playback === 'failed' ? 'failed' : playback === 'pending' ? 'pending' : 'ready';
  const playing = video && copy === 'ready' && playingId === id;
  const startPlaying = useCallback(() => {
    if (video && copy === 'ready') {
      setStartMs(0);
      setPlayingId(id);
    }
  }, [video, copy, id]);
  // A face of the video was clicked: play from the moment it appears (seek when already playing).
  const playFrom = useCallback(
    (ms: number) => {
      if (!video || copy !== 'ready') return;
      if (playingId === id && player.current) {
        player.current.seek(ms);
        return;
      }
      setStartMs(ms);
      setPlayingId(id);
    },
    [video, copy, playingId, id],
  );
  // The link could not be made. A server that cannot be reached (or any other answer than "the copy
  // is not ready") is not a failed copy: say so and keep Play for a retry.
  const onPlayProblem = useCallback(
    (e?: unknown) => {
      setPlayingId(null);
      if (e instanceof ApiError && e.code !== ('playback_not_ready' as string)) {
        toastError(errorMessage(e));
        return;
      }
      setPlayFailed(id);
      setReloadDetail((n) => n + 1);
    },
    [id],
  );
  // Pausing, then the outside player: two programs never play together.
  const playOutside = useCallback(() => {
    player.current?.pause();
    setPlayingId(null);
    void playVideo(id);
  }, [id]);

  // Details of the current photo.
  useEffect(() => {
    const controller = new AbortController();
    call(api.GET('/assets/{id}', { params: { path: { id } }, signal: controller.signal }))
      .then((d) => {
        setDetail(d);
        setDetailFailed(null);
      })
      .catch((e) => {
        if (isAbort(e)) return;
        setDetailFailed(id);
        toastError(errorMessage(e));
      });
    return () => controller.abort();
  }, [id, epoch, reloadDetail]);

  // The photo was changed elsewhere, or its preview has just been made.
  useEffect(
    () =>
      onAssetsChanged((ids, aspects) => {
        if (!ids.includes(id)) return;
        setReloadDetail((n) => n + 1);
        // The state of the playback copy changed: believe the server again.
        if (aspects?.includes('playback')) setPlayFailed(null);
      }),
    [id],
  );

  // The picture. The 1600 px preview is fetched at once; the full-size one only when zoomed in.
  useEffect(() => {
    setWantFull(false);
    if (!summary) return;
    if (summary.read_error) {
      setImageRec({ id, r: { state: 'unreadable' } });
      return;
    }
    const controller = new AbortController();
    loadViewerImage(id, version, 'preview', controller.signal)
      .then((r) => setImageRec({ id, r }))
      .catch((e) => {
        if (!isAbort(e)) setImageRec({ id, r: { state: 'error' } });
      });
    return () => controller.abort();
    // `summary` changes with every patch; only these fields matter.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id, version, summary?.read_error, summary?.previews_ready, epoch]);

  useEffect(() => {
    // A video has no larger picture than its poster frame.
    if (!wantFull || summary?.read_error || isVideo(summary)) return;
    const controller = new AbortController();
    loadViewerImage(id, version, 'full', controller.signal)
      .then((r) => r.state === 'ready' && setFullRec({ id, url: r.url }))
      .catch(() => undefined);
    return () => controller.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantFull, id, version]);

  // What to show, best first: full, preview, or the thumbnail already in memory scaled up.
  const previewUrl = image?.state === 'ready' ? image.url : null;
  const thumbUrl = thumbs.cached(id, version) ?? null;
  const target = fullUrl ?? previewUrl ?? thumbUrl;
  const rank = target === null ? 0 : target === fullUrl ? 3 : target === previewUrl ? 2 : 1;
  // A better picture replaces the current one only once it is decoded: no flicker, no jump.
  useEffect(() => {
    if (!target) return;
    let live = true;
    const show = () => {
      if (!live) return;
      setShown({ id, url: target });
      requestAnimationFrame(() => {
        if (!logged.current.first) {
          logged.current.first = true;
          logMetric('viewer.first_paint_ms', started.current, id);
        }
        if (rank >= 2 && !logged.current.sharp) {
          logged.current.sharp = true;
          logMetric('viewer.sharp_ms', started.current, id);
        }
      });
    };
    // The thumbnail is small and was decoded for the grid: show it at once.
    if (rank === 1 || isDecoded(target)) show();
    else void ensureDecoded(target).then(show, show);
    return () => {
      live = false;
    };
  }, [target, rank, id]);

  // Keep the next two and the previous preview fetched and decoded. A fetch still wanted after a
  // step goes on; one that is no longer wanted is cancelled.
  const prefetching = useRef(new Map<number, AbortController>());
  useEffect(() => {
    const wanted = [items[index + 1], items[index + 2], items[index - 1]].filter(
      (n): n is AssetSummary => !!n && n.previews_ready && !n.read_error,
    );
    const keep = new Set(wanted.map((n) => n.id));
    for (const [pid, c] of prefetching.current) {
      if (!keep.has(pid)) {
        c.abort();
        prefetching.current.delete(pid);
      }
    }
    for (const n of wanted) {
      if (prefetching.current.has(n.id)) continue;
      const c = new AbortController();
      prefetching.current.set(n.id, c);
      void loadViewerImage(n.id, n.edit_version, 'preview', c.signal)
        .then((r) => (r.state === 'ready' && !c.signal.aborted ? ensureDecoded(r.url) : undefined))
        .catch(() => undefined);
    }
  }, [index, items]);
  useEffect(() => {
    const all = prefetching.current;
    return () => {
      all.forEach((c) => c.abort());
      all.clear();
    };
  }, []);

  // Near the end of what is loaded, get more.
  useEffect(() => {
    if (hasMore && index >= items.length - 5) loadMore();
  }, [index, items.length, hasMore, loadMore]);

  // Near the first loaded photo, get the page before it.
  useEffect(() => {
    if (hasPrev && index <= 4) loadPrev?.();
  }, [index, hasPrev, loadPrev, items.length]);

  // A step back past the first loaded photo waits for the page before it, then goes on.
  const stepBack = useRef(false);
  const go = useCallback(
    (to: number) => {
      if (to < 0 && hasPrev && items.length > 0 && items[0]!.id === id) {
        stepBack.current = true;
        loadPrev?.();
        return;
      }
      const target = items[Math.max(0, Math.min(items.length - 1, to))];
      if (target && target.id !== id) setId(target.id);
    },
    [items, id, hasPrev, loadPrev],
  );
  useEffect(() => {
    if (!stepBack.current) return;
    const at = items.findIndex((i) => i.id === id);
    if (at > 0) {
      stepBack.current = false;
      setId(items[at - 1]!.id);
    } else if (!hasPrev) stepBack.current = false;
  }, [items, id, hasPrev]);

  const saveState = useCallback(
    async (patch: { rating?: number | null; is_favourite?: boolean }) => {
      if (!summary) return;
      const next = { rating: summary.rating, is_favourite: summary.is_favourite, ...patch };
      onPatch(id, next);
      setDetail((d) => (d && d.id === id ? { ...d, ...next } : d));
      try {
        await call(api.PUT('/assets/{id}/my-state', { params: { path: { id } }, body: next }));
      } catch (e) {
        onPatch(id, { rating: summary.rating, is_favourite: summary.is_favourite });
        toastError(errorMessage(e));
      }
    },
    [id, summary, onPatch],
  );

  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (typing(e.target) || e.metaKey || e.altKey) return;
      if (e.ctrlKey) {
        // The web view's own page zoom is switched off; these keys zoom the photo instead.
        const k = e.key;
        if (k === '0') {
          if (!video) zoom.current?.fit();
        } else if (k === '+' || k === '=') {
          if (!video) zoom.current?.zoomBy(ZOOM_STEP);
        } else if (k === '-') {
          if (!video) zoom.current?.zoomBy(1 / ZOOM_STEP);
        } else return;
        e.preventDefault();
        e.stopPropagation();
        return;
      }
      let handled = true;
      switch (e.key) {
        case 'ArrowRight':
        case 'ArrowLeft': {
          const rtl = getComputedStyle(root.current!).direction === 'rtl';
          go(index + ((e.key === 'ArrowRight') !== rtl ? 1 : -1));
          break;
        }
        case 'ArrowDown':
        case 'PageDown':
          go(index + 1);
          break;
        case ' ':
          // On a video Space plays, then pauses and resumes; on a photo it steps on.
          if (video) {
            if (playing) player.current?.toggle();
            else startPlaying();
          } else go(index + 1);
          break;
        case 'ArrowUp':
        case 'PageUp':
        case 'Backspace':
          go(index - 1);
          break;
        case 'Home':
          go(0);
          break;
        case 'End':
          go(items.length - 1);
          break;
        case 'Enter':
          if (video) startPlaying();
          else zoom.current?.toggleActual();
          break;
        case 'Escape':
          if (useUi.getState().fullscreen) void useUi.getState().toggleFullscreen();
          else onClose(id);
          break;
        case '+':
        case '=':
          if (!video) zoom.current?.zoomBy(ZOOM_STEP);
          break;
        case '-':
          if (!video) zoom.current?.zoomBy(1 / ZOOM_STEP);
          break;
        case '0':
          if (summary?.rating) void saveState({ rating: null });
          if (!video) zoom.current?.fit();
          break;
        case 'w':
        case 'W':
        case 'd':
        case 'D':
        case 'h':
        case 'H':
        case 'c':
        case 'C':
        case 'a':
        case 'A':
          if (!video) chooseFit(KEY_MODE[e.key.toLowerCase()]!);
          break;
        case 'l':
        case 'L':
          if (!video) chooseFit('window');
          break;
        case 'u':
        case 'U':
          if (!video) toggleUpscale();
          break;
        case '1':
        case '2':
        case '3':
        case '4':
        case '5': {
          const n = Number(e.key);
          void saveState({ rating: summary?.rating === n ? null : n });
          break;
        }
        case 'f':
        case 'F':
          void saveState({ is_favourite: !summary?.is_favourite });
          break;
        case 't':
        case 'T':
          setShowInfo(true);
          setTimeout(() => tagInput.current?.focus(), 0);
          break;
        case 'i':
        case 'I':
          setShowInfo((v) => !v);
          break;
        case 'r':
        case 'R':
          if (!video) rotate(e.shiftKey ? -1 : 1);
          break;
        case 'b':
        case 'B':
          useUi.getState().toggleFilmstrip();
          break;
        case 's':
        case 'S':
          onSlideshow?.(index);
          break;
        case 'e':
        case 'E':
          if (video) toast(t('videoNotForEditing'));
          else if (canEditFiles) void startEdit(id);
          break;
        case 'Delete':
          toast(t('deleteNever'));
          break;
        default:
          handled = false;
      }
      if (handled) {
        e.preventDefault();
        e.stopPropagation();
      }
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [go, index, items.length, id, onClose, saveState, summary, chooseFit, toggleUpscale, rotate, onSlideshow, video, canEditFiles, playing, startPlaying]);

  useEffect(() => {
    root.current?.focus();
  }, []);

  // The 1600 px preview is enough until the photo is shown larger than that.
  const onView = useCallback((v: ViewInfo) => {
    setPercent(Math.round(v.scale * 100));
    if (v.shownPx > 1500) setWantFull(true);
  }, []);
  const src = shown && shown.id === id ? shown.url : null;
  // The panel's space is kept from the moment it is asked for, so stepping to another photo does not make the photo jump.
  // A failed reload of a photo whose details are already shown keeps the panel; only a photo with none gives the space back.
  const infoOn = showInfo && !(detailFailed === id && !(detail && detail.id === id));

  let placeholder: string | null = null;
  if (!src) {
    if (image?.state === 'unreadable') placeholder = video ? t('videoPictureFailed') : t('err_image_unreadable');
    else if (image?.state === 'not_ready' || (summary && !summary.previews_ready && !summary.read_error)) placeholder = t('previewNotReady');
    else if (image?.state === 'missing') placeholder = t('fileMissing');
    else if (image?.state === 'error') placeholder = t('imageLoadFailed');
  }

  const chromeOn = awake || menuOpen;

  function editFromToolbar(el: HTMLElement) {
    if (useEditors.getState().list.editors.length === 0) {
      useUi.getState().openSettings('editors');
      return;
    }
    showMenuAt(el, editMenuItem(id, video)?.submenu ?? [], 'below');
  }

  /** A double-click on the video (or its poster) plays it in the outside player; the controls keep their own. */
  function onVideoDouble(e: React.MouseEvent) {
    const target = e.target as HTMLElement;
    if (target.closest('button')) return;
    if (target.tagName === 'VIDEO') {
      const r = target.getBoundingClientRect();
      if (r.height > 0 && e.clientY > r.bottom - 56) return;
    }
    e.stopPropagation();
    e.preventDefault();
    playOutside();
  }

  function viewerMenu(): MenuItem[] {
    const ui = useUi.getState();
    return [
      { id: 'v-prev', label: t('viewerPrev'), hint: '←', disabled: index <= 0 && !hasPrev, onSelect: () => go(index - 1) },
      { id: 'v-next', label: t('viewerNext'), hint: '→', disabled: index >= items.length - 1 && !hasMore, onSelect: () => go(index + 1) },
      { id: 'v-sep1', separator: true },
      ...(video ? [] : [
      {
        id: 'v-fit',
        label: t('fitGroup'),
        submenu: FIT_MODES.map((m) => ({ id: `v-fit-${m}`, label: t(FIT_LABEL[m].long), hint: FIT_LABEL[m].key, checked: fitMode === m, onSelect: () => chooseFit(m) })),
      },
      { id: 'v-refit', label: t('fitWindow'), hint: 'L', onSelect: () => chooseFit('window') },
      { id: 'v-zoomin', label: t('zoomIn'), hint: '+', onSelect: () => zoom.current?.zoomBy(ZOOM_STEP) },
      { id: 'v-zoomout', label: t('zoomOut'), hint: '−', onSelect: () => zoom.current?.zoomBy(1 / ZOOM_STEP) },
      ]),
      ...(video && copy === 'ready' ? [{ id: 'v-play', label: t('videoPlay'), hint: 'Enter', onSelect: startPlaying }] : []),
      ...(video ? [{ id: 'v-play-out', label: t('videoOpenExternal'), onSelect: playOutside }] : []),
      ...(video ? [] : [
        { id: 'v-actual', label: t('fitActual'), hint: 'Enter', onSelect: () => zoom.current?.toggleActual() },
        { id: 'v-rotate', label: t('rotateView'), hint: 'R', onSelect: () => rotate(1) },
      ]),
      { id: 'v-sep2', separator: true },
      { id: 'v-fav', label: t('favourite'), hint: 'F', checked: !!summary?.is_favourite, onSelect: () => void saveState({ is_favourite: !summary?.is_favourite }) },
      {
        id: 'v-rate',
        label: t('rating'),
        submenu: [
          { id: 'v-rate-0', label: t('noRating'), hint: '0', checked: !summary?.rating, onSelect: () => void saveState({ rating: null }) },
          ...[1, 2, 3, 4, 5].map((n) => ({ id: `v-rate-${n}`, label: '★'.repeat(n), hint: String(n), checked: summary?.rating === n, onSelect: () => void saveState({ rating: n }) })),
        ],
      },
      ...(editMenuItem(id, video) ? [editMenuItem(id, video)!] : []),
      { id: 'v-sep3', separator: true },
      { id: 'v-slideshow', label: t('slideshowFromHere'), hint: 'S', disabled: !onSlideshow, onSelect: () => onSlideshow?.(index) },
      { id: 'v-info', label: t('info'), hint: 'I', checked: showInfo, onSelect: () => setShowInfo((v) => !v) },
      { id: 'v-film', label: t('filmstrip'), hint: 'B', checked: filmstrip, onSelect: ui.toggleFilmstrip },
      { id: 'v-full', label: t('fullscreen'), hint: 'F11', checked: fullscreen, onSelect: () => void ui.toggleFullscreen() },
      { id: 'v-sep4', separator: true },
      { id: 'v-close', label: t('viewerClose'), hint: 'Esc', onSelect: () => onClose(id) },
    ];
  }

  return (
    // The pointer only wakes the chrome; every action is also on the keyboard and in the menus.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
    <div
      className={`viewer${chromeOn ? '' : ' idle'}`}
      data-testid="viewer"
      data-chrome={chromeOn ? 'on' : 'off'}
      ref={root}
      style={{ '--film-h': `${filmH}px`, '--bar-h': `${barH}px` } as React.CSSProperties}
      role="dialog"
      aria-modal="true"
      aria-label={t('viewerLabel')}
      tabIndex={-1}
      onMouseMove={wake}
      onMouseDown={wake}
      onFocus={wake}
      onContextMenu={(e) => showMenu(e, viewerMenu())}
    >
      <main
        className="viewer-stage"
        data-testid="viewer-stage-area"
        data-info={infoOn ? '' : undefined}
        style={{ insetBlockStart: barH, insetBlockEnd: filmH, '--film-h': `${filmH}px` } as React.CSSProperties}
        onDoubleClickCapture={video ? onVideoDouble : undefined}
      >
        {playing ? (
          <VideoPlayer key={id} assetId={id} poster={src} apiRef={player} onProblem={onPlayProblem} startMs={startMs} />
        ) : src ? (
          <ZoomImage
            key={id}
            src={src}
            mode={fitMode}
            upscale={upscale}
            rotation={rotation}
            declared={summary?.width && summary.height ? { w: summary.width, h: summary.height } : null}
            onView={onView}
            apiRef={zoom}
          />
        ) : video ? null : <div className="stage-ph" role="status">{placeholder ?? t('loading')}</div>}
        {video && summary && !playing && (
          <div className="viewer-play" data-testid="viewer-video">
            <div className="stack">
              {copy === 'ready' ? (
                <>
                  <button type="button" className="play-btn" data-testid="viewer-play" aria-keyshortcuts="Enter Space" title={t('videoPlayHint')} onClick={startPlaying}>
                    ▶ {t('videoPlay')}
                  </button>
                  <button type="button" className="play-btn alt" data-testid="viewer-open-external" title={t('videoOpenExternalHint')} onClick={playOutside}>
                    {t('videoOpenExternal')}
                  </button>
                </>
              ) : (
                <PlaybackNotice state={copy} onExternal={playOutside} />
              )}
              <span className="video-note" data-testid="viewer-video-note" dir="auto">
                {videoWord(summary)}
                {summary.read_error === 'corrupt_video' ? ` · ${t('videoPictureFailed')}` : ''}
              </span>
            </div>
          </div>
        )}
      </main>
      <div
        className="viewer-chrome"
        data-info={infoOn ? '' : undefined}
        onMouseEnter={() => {
          hovering.current = true;
          wake();
        }}
        onMouseLeave={() => {
          hovering.current = false;
          wake();
        }}
      >
        <header className="viewer-bar" data-testid="viewer-bar" ref={bar}>
          <button type="button" className="ico" data-testid="viewer-close" aria-label={t('viewerClose')} title={`${t('viewerClose')} (Esc)`} onClick={() => onClose(id)}>
            ←
          </button>
          <span className="position" aria-live="polite">
            {found >= 0 ? t('viewerPosition', { index: index + 1, total: items.length + (hasMore ? '+' : '') }) : ''}
          </span>
          <div className="rating" role="group" aria-label={t('rating')}>
            {[1, 2, 3, 4, 5].map((n) => (
              <button
                key={n}
                type="button"
                className={`star${(summary?.rating ?? 0) >= n ? ' on' : ''}`}
                aria-label={t('rateStars', { count: n })}
                aria-pressed={summary?.rating === n}
                onClick={() => void saveState({ rating: summary?.rating === n ? null : n })}
              >
                ★
              </button>
            ))}
          </div>
          <button type="button" aria-pressed={!!summary?.is_favourite} aria-label={summary?.is_favourite ? t('unfavourite') : t('favourite')} className={`fav-btn${summary?.is_favourite ? ' on' : ''}`} onClick={() => void saveState({ is_favourite: !summary?.is_favourite })}>
            ♥
          </button>
          {!video && (
            <>
          <div className="fit-group" role="group" aria-label={t('fitGroup')} data-testid="viewer-fit-group">
            {FIT_MODES.map((m) => (
              <button
                key={m}
                type="button"
                data-testid={`viewer-fit-${m}`}
                aria-pressed={fitMode === m}
                aria-keyshortcuts={FIT_LABEL[m].key}
                title={`${t(FIT_LABEL[m].long)} (${FIT_LABEL[m].key})`}
                onClick={() => chooseFit(m)}
              >
                {t(FIT_LABEL[m].short)}
              </button>
            ))}
            <label className="check-inline" title={`${t('fitUpscale')} (U)`}>
              <input type="checkbox" data-testid="viewer-fit-upscale" checked={upscale} onChange={toggleUpscale} />
              <span aria-hidden="true">↗</span><span className="sr-only">{t('fitUpscale')}</span>
            </label>
          </div>
          <button type="button" className="ico" data-testid="viewer-refit" aria-keyshortcuts="L" aria-label={t('fitWindow')} title={`${t('fitWindow')} (L)`} onClick={() => chooseFit('window')}>
            ⤢
          </button>
          <button type="button" data-testid="viewer-zoom-out" onClick={() => zoom.current?.zoomBy(1 / ZOOM_STEP)} aria-label={t('zoomOut')}>
            −
          </button>
          <output className="zoom-percent" data-testid="viewer-zoom-percent" aria-label={t('zoomLevel')}>
            {percent === null ? '' : `${percent}%`}
          </output>
          <button type="button" data-testid="viewer-zoom-in" onClick={() => zoom.current?.zoomBy(ZOOM_STEP)} aria-label={t('zoomIn')}>
            +
          </button>
          <button type="button" data-testid="viewer-rotate" aria-label={t('rotateView')} title={`${t('rotateView')} (R)`} onClick={() => rotate(1)}>
            ⟳
          </button>
            </>
          )}
          <button type="button" data-testid="viewer-slideshow" aria-label={t('slideshowFromHere')} title={`${t('slideshowFromHere')} (S)`} disabled={!onSlideshow} onClick={() => onSlideshow?.(index)}>
            ▶
          </button>
          {!video && <button type="button" className="ico" data-testid="viewer-similar" aria-label={t('similarPhotos')} title={t('similarPhotos')} onClick={() => { useBrowse.getState().showSimilar(id); onClose(id); }}>
            ≈
          </button>}
          {canEditFiles && !video && <button type="button" className="ico" data-testid="viewer-edit" aria-label={t('editInDots')} aria-haspopup="menu" aria-keyshortcuts="E" title={`${t('editInDots')} (E)`} onClick={(e) => editFromToolbar(e.currentTarget)}>
            ✎
          </button>}
          <button type="button" className="ico" data-testid="viewer-info" title={`${t('info')} (I)`} aria-pressed={showInfo} aria-keyshortcuts="I" onClick={() => setShowInfo((v) => !v)} aria-label={t('toggleInfo')}>
            ⓘ
          </button>
          <button type="button" data-testid="viewer-fullscreen" aria-pressed={fullscreen} aria-keyshortcuts="F11" aria-label={fullscreen ? t('exitFullscreen') : t('fullscreen')} title={fullscreen ? t('exitFullscreenHint') : `${t('fullscreen')} (F11)`} onClick={() => void useUi.getState().toggleFullscreen()}>
            ⛶
          </button>
        </header>
        <button type="button" className="nav prev" onClick={() => go(index - 1)} disabled={index <= 0 && !hasPrev} aria-label={t('viewerPrev')}>
          ‹
        </button>
        <button type="button" className="nav next" onClick={() => go(index + 1)} disabled={index >= items.length - 1 && !hasMore} aria-label={t('viewerNext')}>
          ›
        </button>
        {filmstrip && <Filmstrip items={items} index={index} onGo={go} />}
      </div>
      {infoOn && (
        <div className="info-drawer" data-testid="info-drawer" style={{ insetBlockEnd: filmH }}>
          <button type="button" className="icon-btn drawer-close" aria-label={t('close')} onClick={() => setShowInfo(false)}>
            ×
          </button>
          {detail && detail.id === id ? (
            <InfoPanel asset={detail} tagInput={tagInput} onChanged={() => setReloadDetail((n) => n + 1)} onPlayFrom={playFrom} />
          ) : (
            <div className="stage-ph" role="status">{t('loading')}</div>
          )}
        </div>
      )}
    </div>
  );
}
