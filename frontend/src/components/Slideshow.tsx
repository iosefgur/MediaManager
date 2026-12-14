import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import type { AssetSummary } from '../api/types';
import { ensureDecoded, forgetDecoded } from '../data/decode';
import { fetchImage } from '../data/images';
import { t } from '../i18n/strings';
import { formatTaken } from '../lib/format';
import { INTERVALS, playOrder, stepPosition } from '../lib/slideshow';
import { loadPrefs, savePrefs, type SlideshowPrefs } from '../platform/prefs';
import { Dialog } from './Dialog';

interface Frame {
  key: number;
  id: number;
  url: string;
  caption: string;
}

interface PlayerProps {
  items: AssetSummary[];
  settings: SlideshowPrefs;
  /** With controls: keys, buttons and a caption toggle. Without: only the pictures (screensaver). */
  controls: boolean;
  onExit?: () => void;
  /** Shown instead of pictures when nothing can be shown. */
  emptyText?: string;
}

const FADE_MS = 900;
const IDLE_MS = 2500;

/** The pictures of a slideshow. Pictures are held in memory only, one on screen and one ahead. */
export function SlidePlayer({ items, settings, controls, onExit, emptyText }: PlayerProps) {
  const playable = useMemo(() => items.filter((i) => i.previews_ready && !i.read_error), [items]);
  const order = useMemo(() => playOrder(playable.length, settings.shuffle), [playable.length, settings.shuffle]);
  const [pos, setPos] = useState(0);
  const posRef = useRef(0);
  const [cur, setCur] = useState<Frame | null>(null);
  const [prev, setPrev] = useState<Frame | null>(null);
  const curRef = useRef<Frame | null>(null);
  const [paused, setPaused] = useState(false);
  const [ended, setEnded] = useState(false);
  const [caption, setCaption] = useState(settings.caption);
  const [idle, setIdle] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const urls = useRef(new Map<number, string>());
  const inflight = useRef(new Map<number, Promise<string | null>>());
  const frameKey = useRef(0);
  const failures = useRef(0);
  const lifetime = useRef(new AbortController());
  const fadeTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  const itemAt = useCallback((p: number) => playable[order[p] ?? -1], [playable, order]);

  const load = useCallback(
    (item: AssetSummary): Promise<string | null> => {
      const have = urls.current.get(item.id);
      if (have) return Promise.resolve(have);
      const running = inflight.current.get(item.id);
      if (running) return running;
      const p = fetchImage(item.id, 'preview', item.edit_version, lifetime.current.signal)
        .then(async (r) => {
          if (r.state !== 'ready') return null;
          // Decoded before it is needed, so the next picture appears without a blank frame.
          await ensureDecoded(r.url).catch(() => undefined);
          if (lifetime.current.signal.aborted) {
            URL.revokeObjectURL(r.url);
            return null;
          }
          urls.current.set(item.id, r.url);
          return r.url;
        })
        .catch(() => null)
        .finally(() => inflight.current.delete(item.id));
      inflight.current.set(item.id, p);
      return p;
    },
    [],
  );

  const prune = useCallback(
    (keep: (number | undefined)[]) => {
      for (const [id, url] of urls.current) {
        if (!keep.includes(id)) {
          forgetDecoded(url);
          URL.revokeObjectURL(url);
          urls.current.delete(id);
        }
      }
    },
    [],
  );

  const move = useCallback(
    (direction: 1 | -1) => {
      const next = stepPosition(posRef.current, playable.length, direction, settings.loop);
      if (next === null) {
        if (direction === 1) setEnded(true);
        return;
      }
      posRef.current = next;
      setPos(next);
      setEnded(false);
    },
    [playable.length, settings.loop],
  );

  // Show the picture at `pos`, then load the one after it.
  useEffect(() => {
    const item = itemAt(pos);
    if (!item) return;
    let alive = true;
    void load(item).then((url) => {
      if (!alive) return;
      if (!url) {
        failures.current++;
        if (failures.current >= playable.length) setEnded(true);
        else move(1);
        return;
      }
      failures.current = 0;
      const frame: Frame = { key: ++frameKey.current, id: item.id, url, caption: item.taken_at ? formatTaken(item.taken_at, item.taken_precision) : '' };
      setPrev(curRef.current);
      curRef.current = frame;
      setCur(frame);
      clearTimeout(fadeTimer.current);
      fadeTimer.current = setTimeout(
        () => {
          setPrev(null);
          prune([curRef.current?.id, itemAt(stepPosition(posRef.current, playable.length, 1, true) ?? 0)?.id]);
        },
        settings.crossfade ? FADE_MS + 100 : 0,
      );
      const ahead = stepPosition(pos, playable.length, 1, settings.loop);
      const aheadItem = ahead === null ? undefined : itemAt(ahead);
      if (aheadItem) void load(aheadItem);
    });
    return () => {
      alive = false;
    };
  }, [pos, itemAt, load, move, prune, playable.length, settings.crossfade, settings.loop]);

  // Move on after the interval.
  useEffect(() => {
    if (!cur || paused || ended || playable.length < 2) return;
    const timer = setTimeout(() => move(1), settings.intervalSec * 1000);
    return () => clearTimeout(timer);
  }, [cur, paused, ended, playable.length, settings.intervalSec, move]);

  useEffect(() => {
    const life = lifetime.current;
    const map = urls.current;
    return () => {
      life.abort();
      clearTimeout(fadeTimer.current);
      for (const url of map.values()) URL.revokeObjectURL(url);
      map.clear();
    };
  }, []);

  // Interactive keys. Captured first so the screen behind the slideshow does not hear them.
  useEffect(() => {
    if (!controls) return;
    function onKey(e: KeyboardEvent) {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const rtl = root.current ? getComputedStyle(root.current).direction === 'rtl' : false;
      let handled = true;
      switch (e.key) {
        case ' ':
          setPaused((p) => !p);
          break;
        case 'ArrowRight':
          move(rtl ? -1 : 1);
          break;
        case 'ArrowLeft':
          move(rtl ? 1 : -1);
          break;
        case 'ArrowDown':
        case 'PageDown':
          move(1);
          break;
        case 'ArrowUp':
        case 'PageUp':
          move(-1);
          break;
        case 'i':
        case 'I':
          setCaption((c) => !c);
          break;
        case 'Escape':
          onExit?.();
          break;
        default:
          handled = false;
      }
      if (handled) {
        e.preventDefault();
        e.stopPropagation();
      }
    }
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [controls, move, onExit]);

  // Hide the pointer and the buttons after a while.
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const wake = () => {
      setIdle(false);
      clearTimeout(timer);
      timer = setTimeout(() => setIdle(true), IDLE_MS);
    };
    wake();
    window.addEventListener('mousemove', wake);
    return () => {
      clearTimeout(timer);
      window.removeEventListener('mousemove', wake);
    };
  }, []);

  useEffect(() => {
    root.current?.focus();
  }, []);

  const hidden = !controls || idle;
  return (
    <div
      ref={root}
      className={`slideshow${idle || !controls ? ' idle' : ''}${settings.crossfade ? ' fade' : ''}`}
      data-testid="slideshow"
      role="dialog"
      aria-modal="true"
      aria-label={t('slideshowLabel')}
      tabIndex={-1}
    >
      {prev && <img key={prev.key} className="ss-img prev" src={prev.url} alt="" draggable={false} />}
      {cur && <img key={cur.key} className="ss-img cur" data-testid="slideshow-image" data-asset-id={cur.id} src={cur.url} alt={cur.caption} draggable={false} />}
      {playable.length === 0 && (
        <p className="ss-msg" role="status">
          {emptyText ?? t('slideshowEmpty')}
        </p>
      )}
      {playable.length > 0 && !cur && !ended && (
        <p className="ss-msg" role="status">
          {t('slideshowLoading')}
        </p>
      )}
      {ended && (
        <p className="ss-msg" role="status" data-testid="slideshow-end">
          {t('slideshowEnd')}
        </p>
      )}
      {controls && caption && cur?.caption && (
        <p className="ss-caption" data-testid="slideshow-caption" dir="auto">
          {cur.caption}
        </p>
      )}
      {controls && (
        <div className={`ss-bar${hidden ? ' gone' : ''}`} role="toolbar" aria-label={t('slideshowLabel')}>
          <span data-testid="slideshow-position" aria-live="off">
            {playable.length > 0 ? t('viewerPosition', { index: pos + 1, total: playable.length }) : ''}
          </span>
          <button type="button" data-testid="slideshow-prev" onClick={() => move(-1)} aria-label={t('slideshowPrev')}>
            ‹
          </button>
          <button type="button" data-testid="slideshow-playpause" aria-pressed={paused} onClick={() => setPaused((p) => !p)}>
            {paused ? t('slideshowPlay') : t('slideshowPause')}
          </button>
          <button type="button" data-testid="slideshow-next" onClick={() => move(1)} aria-label={t('slideshowNext')}>
            ›
          </button>
          <button type="button" data-testid="slideshow-caption-toggle" aria-pressed={caption} onClick={() => setCaption((c) => !c)}>
            {t('slideshowCaption')}
          </button>
          <button type="button" data-testid="slideshow-exit" onClick={onExit}>
            {t('slideshowExit')}
          </button>
          {paused && <strong data-testid="slideshow-paused">{t('slideshowPaused')}</strong>}
        </div>
      )}
    </div>
  );
}

/** Asks for the options, then plays full screen. Esc leaves. */
export function Slideshow({ items, onClose }: { items: AssetSummary[]; onClose: () => void }) {
  const [settings, setSettings] = useState<SlideshowPrefs>(() => loadPrefs().slideshow);
  const [started, setStarted] = useState(false);

  const exit = useCallback(() => {
    if (document.fullscreenElement) void document.exitFullscreen().catch(() => undefined);
    onClose();
  }, [onClose]);

  // Leaving full screen with Esc (which the browser takes) also leaves the slideshow.
  useEffect(() => {
    if (!started) return;
    const onChange = () => {
      if (!document.fullscreenElement) onClose();
    };
    document.addEventListener('fullscreenchange', onChange);
    return () => document.removeEventListener('fullscreenchange', onChange);
  }, [started, onClose]);

  function begin() {
    savePrefs({ slideshow: settings });
    // Needs this click; if the web view refuses, the overlay still fills the window.
    void document.documentElement.requestFullscreen?.().catch(() => undefined);
    setStarted(true);
  }

  if (started) return <SlidePlayer items={items} settings={settings} controls onExit={exit} />;

  const patch = (p: Partial<SlideshowPrefs>) => setSettings((s) => ({ ...s, ...p }));
  return (
    <Dialog title={t('slideshow')} onClose={onClose}>
      <form
        className="stack"
        data-testid="slideshow-options"
        onSubmit={(e) => {
          e.preventDefault();
          begin();
        }}
      >
        <label>
          {t('slideshowInterval')}
          <select data-testid="slideshow-interval" value={settings.intervalSec} onChange={(e) => patch({ intervalSec: Number(e.target.value) })}>
            {[...new Set<number>([...INTERVALS, settings.intervalSec])].sort((a, b) => a - b).map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <label>
          {t('slideshowOrder')}
          <select data-testid="slideshow-order" value={settings.shuffle ? 'shuffle' : 'set'} onChange={(e) => patch({ shuffle: e.target.value === 'shuffle' })}>
            <option value="set">{t('slideshowOrderSet')}</option>
            <option value="shuffle">{t('slideshowOrderShuffle')}</option>
          </select>
        </label>
        <label className="check">
          <input type="checkbox" data-testid="slideshow-loop" checked={settings.loop} onChange={(e) => patch({ loop: e.target.checked })} />
          {t('slideshowLoop')}
        </label>
        <label className="check">
          <input type="checkbox" data-testid="slideshow-crossfade" checked={settings.crossfade} onChange={(e) => patch({ crossfade: e.target.checked })} />
          {t('slideshowCrossfade')}
        </label>
        <label className="check">
          <input type="checkbox" data-testid="slideshow-caption" checked={settings.caption} onChange={(e) => patch({ caption: e.target.checked })} />
          {t('slideshowCaption')}
        </label>
        <p className="hint">{t('slideshowKeys')}</p>
        <div className="row end">
          <button type="button" onClick={onClose}>
            {t('cancel')}
          </button>
          <button type="submit" className="primary" data-testid="slideshow-begin" data-autofocus>
            {t('slideshowStart')}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
