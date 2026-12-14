import { clampThumb } from '../lib/thumbSize';
import { isFitMode, type FitMode } from '../lib/fit';

/** Non-secret preferences. The token is never stored here. */
const KEY = 'mm.prefs.v1';

export interface SlideshowPrefs {
  intervalSec: number;
  shuffle: boolean;
  loop: boolean;
  crossfade: boolean;
  /** Show the date of the photo. */
  caption: boolean;
}

export interface Prefs {
  server: string;
  username: string;
  theme: 'auto' | 'light' | 'dark';
  /** True once the person has picked a theme; until then the default (dark) applies, whatever an older version stored. */
  themeSet: boolean;
  /** Row height (justified) or cell size (square), in px. */
  thumbSize: number;
  layout: 'justified' | 'square';
  sidebarOpen: boolean;
  /** Strip of neighbouring photos at the bottom of the viewer. */
  filmstrip: boolean;
  fit: FitMode;
  /** Let fit modes enlarge a small photo beyond 100%. */
  fitUpscale: boolean;
  slideshow: SlideshowPrefs;
}

export const defaultSlideshow: SlideshowPrefs = { intervalSec: 5, shuffle: false, loop: true, crossfade: true, caption: true };

const defaults: Prefs = { server: '', username: '', theme: 'dark', themeSet: false, thumbSize: 200, layout: 'justified', sidebarOpen: true, filmstrip: false, fit: 'window', fitUpscale: false, slideshow: defaultSlideshow };

export function loadPrefs(): Prefs {
  try {
    const raw = localStorage.getItem(KEY);
    const parsed = raw ? (JSON.parse(raw) as Partial<Prefs>) : {};
    const themeSet = parsed.themeSet === true && (parsed.theme === 'auto' || parsed.theme === 'light' || parsed.theme === 'dark');
    return {
      ...defaults,
      ...parsed,
      theme: themeSet ? parsed.theme! : defaults.theme,
      themeSet,
      layout: parsed.layout === 'square' ? 'square' : 'justified',
      sidebarOpen: parsed.sidebarOpen !== false,
      filmstrip: parsed.filmstrip === true,
      thumbSize: clampThumb(Number(parsed.thumbSize ?? defaults.thumbSize) || defaults.thumbSize),
      fit: isFitMode(parsed.fit) ? parsed.fit : defaults.fit,
      slideshow: { ...defaultSlideshow, ...(parsed.slideshow ?? {}) },
    };
  } catch {
    return { ...defaults };
  }
}

export function savePrefs(patch: Partial<Prefs>): Prefs {
  const next = { ...loadPrefs(), ...patch, ...(patch.theme ? { themeSet: true } : {}) };
  try {
    localStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    // Preferences are optional.
  }
  return next;
}

export function applyTheme(theme: Prefs['theme']): void {
  // Dark is the base look in the style sheet; "auto" follows the system through a media query.
  document.documentElement.dataset['theme'] = theme;
}
