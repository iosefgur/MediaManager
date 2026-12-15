export const INTERVALS = [3, 5, 10, 20] as const;

/** A play order for `count` photos: the given order, or a shuffle (Fisher-Yates). */
export function playOrder(count: number, shuffle: boolean, random: () => number = Math.random): number[] {
  const order = Array.from({ length: count }, (_, i) => i);
  if (!shuffle) return order;
  for (let i = order.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1));
    [order[i], order[j]] = [order[j]!, order[i]!];
  }
  return order;
}

/** The position after a step, or null at the end when not looping. */
export function stepPosition(pos: number, count: number, direction: 1 | -1, loop: boolean): number | null {
  if (count <= 0) return null;
  const next = pos + direction;
  if (next >= 0 && next < count) return next;
  return loop ? (next + count) % count : null;
}

export const TRANSITIONS = ['none', 'crossfade', 'fadeblack', 'slide', 'wipe', 'zoom', 'kenburns', 'random'] as const;
export type SlideTransition = (typeof TRANSITIONS)[number];
/** What actually runs for one change of picture; `random` is resolved to one of the first kind. */
export type ConcreteTransition = Exclude<SlideTransition, 'random'>;
/** The ones `random` may pick: never none, never slow pan and zoom. */
export const RANDOM_POOL: ConcreteTransition[] = ['crossfade', 'fadeblack', 'slide', 'wipe', 'zoom'];

export const SPEEDS = ['fast', 'normal', 'slow'] as const;
export type SlideSpeed = (typeof SPEEDS)[number];
export const SPEED_MS: Record<SlideSpeed, number> = { fast: 500, normal: 900, slow: 1800 };

export function isTransition(v: unknown): v is SlideTransition {
  return typeof v === 'string' && (TRANSITIONS as readonly string[]).includes(v);
}
export function isSpeed(v: unknown): v is SlideSpeed {
  return typeof v === 'string' && (SPEEDS as readonly string[]).includes(v);
}

/** Pick a transition for `random`, different from the previous pick. */
export function pickRandom(previous: ConcreteTransition | null, random: () => number = Math.random): ConcreteTransition {
  const pool = RANDOM_POOL.filter((x) => x !== previous);
  return pool[Math.min(pool.length - 1, Math.floor(random() * pool.length))]!;
}

export interface SlideshowPrefs {
  intervalSec: number;
  shuffle: boolean;
  loop: boolean;
  transition: SlideTransition;
  speed: SlideSpeed;
  /** Show the date of the photo. */
  caption: boolean;
}

export const defaultSlideshow: SlideshowPrefs = { intervalSec: 5, shuffle: false, loop: true, transition: 'crossfade', speed: 'normal', caption: true };

/** Saved settings from any version: an old `crossfade` flag becomes a transition; unknown values fall back. */
export function normalizeSlideshow(raw: unknown): SlideshowPrefs {
  const r = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
  const d = defaultSlideshow;
  const transition = isTransition(r['transition']) ? r['transition'] : r['crossfade'] === false ? 'none' : 'crossfade';
  const interval = Number(r['intervalSec']);
  return {
    intervalSec: Number.isFinite(interval) && interval > 0 ? interval : d.intervalSec,
    shuffle: typeof r['shuffle'] === 'boolean' ? r['shuffle'] : d.shuffle,
    loop: typeof r['loop'] === 'boolean' ? r['loop'] : d.loop,
    transition,
    speed: isSpeed(r['speed']) ? r['speed'] : d.speed,
    caption: typeof r['caption'] === 'boolean' ? r['caption'] : d.caption,
  };
}
