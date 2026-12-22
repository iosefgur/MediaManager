import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';

import type { AssetSummary } from '../api/types';
import { ensureDecoded, forgetDecoded } from '../data/decode';
import { fetchImage } from '../data/images';
import { t } from '../i18n/strings';
import { formatTaken } from '../lib/format';
import { INTERVALS, SPEEDS, SPEED_MS, TRANSITIONS, pickRandom, playOrder, stepPosition, type ConcreteTransition, type SlideSpeed, type SlideTransition } from '../lib/slideshow';
import { loadPrefs, savePrefs, type SlideshowPrefs } from '../platform/prefs';
import { Dialog } from './Dialog';

interface Frame {
  key: number;
  id: number;
  url: string;
  caption: string;
  /** Slow pan and zoom: which of the four movements (-1: none). */
  kb: number;
}

/** What the last change of picture does: the new picture comes in, the old one goes out the same way. */
interface Motion {
  t: ConcreteTransition;
  /** +1: the new picture arrives from the inline end (right in left-to-right text); -1: from the inline start. */
  sx: 1 | -1;
  ms: number;
}

interface View {
  cur: Frame | null;
  /** The picture on its way out; at most one, so quick changes never leave old pictures behind. */
  prev: Frame | null;
  motion: Motion;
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

const IDLE_MS = 2500;

function reducedMotion(): boolean {
  return typeof window !== 'undefined' && !!window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/** The pictures of a slideshow. Pictures are held in memory only, one on screen and one ahead. */
export function SlidePlayer({ items, settings, controls, onExit, emptyText }: PlayerProps) {
  const playable = useMemo(() => items.filter((i) => i.previews_ready && !i.read_error && i.asset_type !== 'video'), [items]);
  const order = useMemo(() => playOrder(playable.length, settings.shuffle), [playable.length, settings.shuffle]);
  const [pos, setPos] = useState(0);
  const posRef = useRef(0);
  const [view, setView] = useState<View>({ cur: null, prev: null, motion: { t: 'none', sx: 1, ms: 0 } });
  const { cur, prev, motion } = view;
  const curRef = useRef<Frame | null>(null);
  const outRef = useRef<Frame | null>(null);
  const wayRef = useRef<1 | -1>(1);
  const lastRandom = useRef<ConcreteTransition | null>(null);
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

  // First of the effects, so it also runs first when StrictMode mounts the component a second time: that mount needs a live controller of its own.
  useEffect(() => {
    if (lifetime.current.signal.aborted) {
      lifetime.current = new AbortController();
      inflight.current.clear();
    }
    const life = lifetime.current;
    const map = urls.current;
    return () => {
      life.abort();
      clearTimeout(fadeTimer.current);
      for (const url of map.values()) URL.revokeObjectURL(url);
      map.clear();
    };
  }, []);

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

  // Free every picture that is not on screen, leaving, or about to be shown.
  const prune = useCallback(() => {
    const here = posRef.current;
    const ahead = stepPosition(here, playable.length, 1, true);
    const keep = [curRef.current?.id, outRef.current?.id, itemAt(here)?.id, ahead === null ? undefined : itemAt(ahead)?.id];
    for (const [id, url] of urls.current) {
      if (!keep.includes(id)) {
        forgetDecoded(url);
        URL.revokeObjectURL(url);
        urls.current.delete(id);
      }
    }
  }, [itemAt, playable.length]);

  const move = useCallback(
    (direction: 1 | -1) => {
      const next = stepPosition(posRef.current, playable.length, direction, settings.loop);
      if (next === null) {
        if (direction === 1) setEnded(true);
        return;
      }
      posRef.current = next;
      wayRef.current = direction;
      setPos(next);
      setEnded(false);
    },
    [playable.length, settings.loop],
  );

  // Show the picture at `pos`, then load the one after it.
  useEffect(() => {
    const item = itemAt(pos);
    if (!item || curRef.current?.id === item.id) return;
    let alive = true;
    void load(item).then((url) => {
      if (!alive) {
        // Arrived after the person moved on: free it unless it is still wanted.
        prune();
        return;
      }
      if (!url) {
        failures.current++;
        if (failures.current >= playable.length) setEnded(true);
        else move(1);
        return;
      }
      failures.current = 0;
      const first = curRef.current === null;
      let t: ConcreteTransition;
      if (reducedMotion() || settings.transition === 'none') t = 'none';
      else if (settings.transition === 'random') {
        t = pickRandom(lastRandom.current);
        lastRandom.current = t;
      } else t = settings.transition;
      // The first picture only fades in.
      if (first && t !== 'none' && t !== 'kenburns') t = 'crossfade';
      const ms = t === 'none' ? 0 : SPEED_MS[settings.speed];
      const rtl = root.current ? getComputedStyle(root.current).direction === 'rtl' : false;
      const sx: 1 | -1 = (wayRef.current === 1) === !rtl ? 1 : -1;
      const key = ++frameKey.current;
      const frame: Frame = { key, id: item.id, url, caption: item.taken_at ? formatTaken(item.taken_at, item.taken_precision) : '', kb: t === 'kenburns' ? key % 4 : -1 };
      const leaving = ms > 0 ? curRef.current : null;
      curRef.current = frame;
      outRef.current = leaving;
      setView({ cur: frame, prev: leaving, motion: { t, sx, ms } });
      clearTimeout(fadeTimer.current);
      if (leaving) {
        fadeTimer.current = setTimeout(() => {
          outRef.current = null;
          setView((v) => (v.cur?.key === frame.key ? { ...v, prev: null } : v));
          prune();
        }, ms + 100);
      }
      prune();
      const ahead = stepPosition(pos, playable.length, 1, settings.loop);
      const aheadItem = ahead === null ? undefined : itemAt(ahead);
      if (aheadItem) void load(aheadItem);
    });
    return () => {
      alive = false;
    };
  }, [pos, itemAt, load, move, prune, playable.length, settings.transition, settings.speed, settings.loop]);

  // Move on after the interval.
  useEffect(() => {
    if (!cur || paused || ended || playable.length < 2) return;
    const timer = setTimeout(() => move(1), settings.intervalSec * 1000);
    return () => clearTimeout(timer);
  }, [cur, paused, ended, playable.length, settings.intervalSec, move]);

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
      className={`slideshow${idle || !controls ? ' idle' : ''}${paused ? ' paused' : ''}`}
      data-testid="slideshow"
      role="dialog"
      aria-modal="true"
      aria-label={t('slideshowLabel')}
      tabIndex={-1}
    >
      {[prev, cur].map(
        (f) =>
          f && (
            <div
              key={f.key}
              className={`ss-frame t-${motion.t} ${f === cur ? 'in' : 'out'} ${motion.sx > 0 ? 'pos' : 'neg'}`}
              style={{ '--ss-ms': `${motion.ms}ms` } as CSSProperties}
              data-testid={f === cur ? 'slideshow-frame' : 'slideshow-frame-out'}
            >
              <img
                className={`ss-img${f.kb >= 0 ? ` kb kb${f.kb}` : ''}`}
                style={f.kb >= 0 ? { animationDuration: `${settings.intervalSec * 1000 + SPEED_MS[settings.speed]}ms` } : undefined}
                data-testid={f === cur ? 'slideshow-image' : undefined}
                data-asset-id={f.id}
                src={f.url}
                alt={f === cur ? f.caption : ''}
                draggable={false}
              />
            </div>
          ),
      )}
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
        <label>
          {t('slideshowTransition')}
          <select data-testid="slideshow-transition" value={settings.transition} onChange={(e) => patch({ transition: e.target.value as SlideTransition })}>
            {TRANSITIONS.map((x) => (
              <option key={x} value={x}>
                {t(`transition_${x}`)}
              </option>
            ))}
          </select>
        </label>
        <label>
          {t('slideshowSpeed')}
          <select data-testid="slideshow-speed" value={settings.speed} onChange={(e) => patch({ speed: e.target.value as SlideSpeed })}>
            {SPEEDS.map((x) => (
              <option key={x} value={x}>
                {t(`speed_${x}`)}
              </option>
            ))}
          </select>
        </label>
        <label className="check">
          <input type="checkbox" data-testid="slideshow-caption-option" checked={settings.caption} onChange={(e) => patch({ caption: e.target.checked })} />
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
