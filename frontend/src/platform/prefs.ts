import { clampThumb } from '../lib/thumbSize';
import { clampSize, LIST_FACE, PAGE_FACE } from '../lib/faceSize';
import { normalizeSaved, resolveTheme, type Resolved, type SavedTheme } from '../lib/themes';
import { THEME_VARS, type ThemeVars } from '../lib/themeGen';
import { defaultSlideshow, normalizeSlideshow, type SlideshowPrefs } from '../lib/slideshow';

export { defaultSlideshow, type SlideshowPrefs };

/** Non-secret preferences. The token is never stored here. */
const KEY = 'mm.prefs.v1';

export interface Prefs {
  server: string;
  username: string;
  theme: 'auto' | 'light' | 'dark';
  /** True once the person has picked a theme; until then the default (dark) applies, whatever an older version stored. */
  themeSet: boolean;
  /** A ready-made ("ready:...") or saved ("my:...") theme; it wins over `theme`, which stays as the fallback. */
  themeId?: string;
  /** Themes made in the themes window, this PC only: name, base colour, mode and strength; the colours are computed on load. */
  customThemes: SavedTheme[];
  /** Row height (justified) or cell size (square), in px. */
  thumbSize: number;
  layout: 'justified' | 'square';
  sidebarOpen: boolean;
  /** Strip of neighbouring photos at the bottom of the viewer. */
  filmstrip: boolean;
  /** Let fit modes enlarge a small photo beyond 100%. */
  fitUpscale: boolean;
  slideshow: SlideshowPrefs;
  /** The People list: most photos first, or alphabetical (the server's order). */
  peopleSort: 'photos' | 'name';
  /** Face crop size in the group list and on the pages of faces, in px. */
  listFace: number;
  pageFace: number;
}

const defaults: Prefs = { server: '', username: '', theme: 'dark', themeSet: false, customThemes: [], thumbSize: 200, layout: 'justified', sidebarOpen: true, filmstrip: false, fitUpscale: false, slideshow: defaultSlideshow, peopleSort: 'photos', listFace: LIST_FACE.initial, pageFace: PAGE_FACE.initial };

export function loadPrefs(): Prefs {
  try {
    const raw = localStorage.getItem(KEY);
    // An older version also saved the fit mode; it is no longer a preference, so it is dropped here and on the next save.
    const parsed = (raw ? JSON.parse(raw) : {}) as Partial<Prefs> & { fit?: unknown };
    delete parsed.fit;
    const themeSet = parsed.themeSet === true && (parsed.theme === 'auto' || parsed.theme === 'light' || parsed.theme === 'dark');
    return {
      ...defaults,
      ...parsed,
      theme: themeSet ? parsed.theme! : defaults.theme,
      themeSet,
      customThemes: normalizeSaved(parsed.customThemes),
      themeId: typeof parsed.themeId === 'string' && parsed.themeId.length <= 64 ? parsed.themeId : undefined,
      layout: parsed.layout === 'square' ? 'square' : 'justified',
      sidebarOpen: parsed.sidebarOpen !== false,
      filmstrip: parsed.filmstrip === true,
      thumbSize: clampThumb(Number(parsed.thumbSize ?? defaults.thumbSize) || defaults.thumbSize),
      slideshow: normalizeSlideshow(parsed.slideshow),
      peopleSort: parsed.peopleSort === 'name' ? 'name' : 'photos',
      listFace: clampSize(LIST_FACE, Number(parsed.listFace) || LIST_FACE.initial),
      pageFace: clampSize(PAGE_FACE, Number(parsed.pageFace) || PAGE_FACE.initial),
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

function clearVars(root: HTMLElement): void {
  for (const name of THEME_VARS) root.style.removeProperty(name);
  root.style.removeProperty('color-scheme');
}

export function applyTheme(theme: Prefs['theme']): void {
  // Dark is the base look in the style sheet; "auto" follows the system through a media query.
  const root = document.documentElement;
  clearVars(root);
  root.dataset['theme'] = theme;
}

/** Put generated colours on the page. `data-theme="custom"` matches no rule, so only these variables (and the base ones) apply. */
export function applyVars(vars: ThemeVars, mode: 'dark' | 'light'): void {
  const root = document.documentElement;
  root.dataset['theme'] = 'custom';
  for (const name of THEME_VARS) root.style.setProperty(name, vars[name]);
  root.style.setProperty('color-scheme', mode);
}

export function applyResolved(r: Resolved): void {
  if (r.kind === 'standard') applyTheme(r.theme);
  else applyVars(r.vars, r.mode);
}

/** The saved choice, on the page. Anything unknown or broken falls back to the standard theme; this never throws. */
export function applySavedTheme(prefs: Prefs = loadPrefs()): void {
  try {
    applyResolved(resolveTheme(prefs.theme, prefs.themeId, prefs.customThemes));
  } catch {
    applyTheme('dark');
  }
}
