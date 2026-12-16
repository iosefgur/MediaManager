/**
 * Theme generator: from one base colour, a mode (dark or light) and a tint strength, compute every colour variable of the app.
 * Pure functions, no dependency. Colours are worked out in OKLCH (lightness, chroma, hue); a colour outside the sRGB gamut loses
 * chroma, not lightness or hue. Lightness is then moved, step by step, until the contrast of the final 8-bit colours reaches the target.
 */

export type ThemeMode = 'dark' | 'light';
export type TintStrength = 'none' | 'little' | 'strong';
export type ContrastLevel = 'normal' | 'high';

export interface ThemeSpec {
  base: string;
  mode: ThemeMode;
  strength: TintStrength;
  /** "high" asks for 7:1 on text, links and status colours, and 4.5:1 on control borders and the focus ring. */
  contrast?: ContrastLevel;
}

/** Bump when the colours a spec produces change on purpose. */
export const GENERATOR_VERSION = 1;

/** Variables the generator sets (all of them), in a fixed order. */
export const THEME_VARS = [
  '--bg', '--panel', '--panel-2', '--text', '--muted', '--border', '--control-border', '--accent', '--accent-text', '--focus',
  '--danger', '--on-danger', '--warn-bg', '--warn-text', '--ok', '--sel', '--event', '--rule', '--scrim',
  '--scroll-thumb', '--scroll-thumb-hover', '--scroll-track', '--sb-thumb', '--sb-hover', '--sb-track', '--sb-line',
] as const;
export type ThemeVar = (typeof THEME_VARS)[number];
export type ThemeVars = Record<ThemeVar, string>;

/** Hues (OKLCH degrees) of the status colours. Whatever the base, these stay recognisable. */
export const STATUS_HUE = { danger: 27, warn: 95, ok: 150 } as const;
/** The accent keeps at least this many degrees of hue from every status colour. */
export const MIN_ACCENT_GAP = 25;

// ---------- Hex and sRGB ----------

export function normalizeHex(input: string): string | null {
  const m = /^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.exec(input.trim());
  if (!m) return null;
  let h = m[1]!.toLowerCase();
  if (h.length === 3) h = [...h].map((c) => c + c).join('');
  return `#${h}`;
}

function hexToRgb(hex: string): [number, number, number] {
  const n = normalizeHex(hex) ?? '#000000';
  return [parseInt(n.slice(1, 3), 16), parseInt(n.slice(3, 5), 16), parseInt(n.slice(5, 7), 16)];
}

const byteHex = (v: number) => Math.round(Math.min(255, Math.max(0, v * 255))).toString(16).padStart(2, '0');
const toLinear = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const fromLinear = (c: number) => (c <= 0.0031308 ? c * 12.92 : 1.055 * c ** (1 / 2.4) - 0.055);

/** WCAG relative luminance of a #rrggbb colour. */
export function luminance(hex: string): number {
  const [r, g, b] = hexToRgb(hex).map((v) => toLinear(v / 255)) as [number, number, number];
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG contrast ratio, 1 to 21. */
export function contrastRatio(a: string, b: string): number {
  const la = luminance(a);
  const lb = luminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

// ---------- OKLCH ----------

export interface Lch {
  l: number;
  c: number;
  h: number;
}

function linearToOklab(r: number, g: number, b: number): [number, number, number] {
  const l = Math.cbrt(0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b);
  const m = Math.cbrt(0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b);
  const s = Math.cbrt(0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b);
  return [
    0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s,
    1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s,
    0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s,
  ];
}

function oklabToLinear(L: number, a: number, b: number): [number, number, number] {
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [
    4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s,
  ];
}

export function hexToLch(hex: string): Lch {
  const [r, g, b] = hexToRgb(hex).map((v) => toLinear(v / 255)) as [number, number, number];
  const [L, a, bb] = linearToOklab(r, g, b);
  const c = Math.hypot(a, bb);
  const h = c < 1e-4 ? 0 : ((Math.atan2(bb, a) * 180) / Math.PI + 360) % 360;
  return { l: L, c, h };
}

const EPS = 1e-4;
const inGamut = (rgb: [number, number, number]) => rgb.every((v) => v >= -EPS && v <= 1 + EPS);

function lchToLinear(l: number, c: number, h: number): [number, number, number] {
  const rad = (h * Math.PI) / 180;
  return oklabToLinear(l, c * Math.cos(rad), c * Math.sin(rad));
}

/** Gamut clipping: keep lightness and hue, take away chroma until the colour fits sRGB. */
export function lchToHex(l: number, c: number, h: number): string {
  if (l <= 0) return '#000000';
  if (l >= 1) return '#ffffff';
  let rgb = lchToLinear(l, c, h);
  if (!inGamut(rgb)) {
    let lo = 0;
    let hi = c;
    for (let i = 0; i < 24; i++) {
      const mid = (lo + hi) / 2;
      if (inGamut(lchToLinear(l, mid, h))) lo = mid;
      else hi = mid;
    }
    rgb = lchToLinear(l, lo, h);
  }
  return `#${rgb.map((v) => byteHex(fromLinear(Math.min(1, Math.max(0, v))))).join('')}`;
}

/** Smallest angle between two hues, 0 to 180. */
export function hueGap(a: number, b: number): number {
  const d = Math.abs(((a - b) % 360 + 360) % 360);
  return d > 180 ? 360 - d : d;
}

/**
 * The hue for the accent: the base hue, moved only when it is closer than MIN_ACCENT_GAP degrees to a status colour.
 * Moves to the nearest hue that is clear of all three.
 */
export function accentHue(hue: number): number {
  const hues = Object.values(STATUS_HUE);
  const clear = (h: number) => hues.every((s) => hueGap(h, s) >= MIN_ACCENT_GAP);
  if (clear(hue)) return hue;
  for (let d = 1; d <= 180; d++) {
    for (const h of [(hue + d) % 360, (hue - d + 360) % 360]) if (clear(h)) return h;
  }
  return hue;
}

// ---------- Fitting ----------

const STEP = 0.004;
const MARGIN = 0.02;

/**
 * Starting at lightness `from`, move `dir` (+1 lighter, -1 darker) until `ok` accepts the colour.
 * Gives the extreme (white or black) if nothing earlier does.
 */
function fit(h: number, c: number, from: number, dir: 1 | -1, ok: (hex: string) => boolean): string {
  let last = lchToHex(from, c, h);
  for (let l = from; l >= 0 && l <= 1; l += dir * STEP) {
    last = lchToHex(l, c, h);
    if (ok(last)) return last;
  }
  const end = dir === 1 ? '#ffffff' : '#000000';
  return ok(end) ? end : last;
}

const minContrast = (hex: string, on: readonly string[]) => Math.min(...on.map((s) => contrastRatio(hex, s)));
const atLeast = (target: number, on: readonly string[]) => (hex: string) => minContrast(hex, on) >= target + MARGIN;

const STRENGTH: Record<TintStrength, number> = { none: 0, little: 0.1, strong: 0.35 };

/** Every colour variable for a spec. Invalid hex falls back to a neutral blue base. */
export function generateTheme(spec: ThemeSpec): ThemeVars {
  const base = hexToLch(normalizeHex(spec.base) ?? '#4a7bd8');
  const dark = spec.mode === 'dark';
  const high = spec.contrast === 'high';
  const dir: 1 | -1 = dark ? 1 : -1;
  const text = high ? 7 : 4.5;
  const chromatic = base.c >= 0.03;
  const hue = chromatic ? base.h : 260;
  const sc = Math.min(base.c, 0.2) * STRENGTH[spec.strength];

  // Surfaces: tinted with the base hue, lightness fixed by the mode.
  const sl = dark ? (high ? [0.1, 0.15, 0.2] : [0.17, 0.215, 0.26]) : [0.955, 0.995, 0.925];
  const bg = lchToHex(sl[0]!, sc, base.h);
  const panel = lchToHex(sl[1]!, sc, base.h);
  const panel2 = lchToHex(sl[2]!, sc, base.h);
  const track = lchToHex(dark ? sl[2]! - 0.02 : 0.9, sc, base.h);

  // Accent colour and the tint of the selected row use the (possibly moved) accent hue.
  const ah = accentHue(hue);
  const ac = chromatic ? Math.min(Math.max(base.c, 0.1), 0.2) : 0.14;
  const sel = lchToHex(dark ? sl[2]! + 0.075 : 0.89, [0.05, 0.06, 0.08][['none', 'little', 'strong'].indexOf(spec.strength)]!, ah);
  const surfaces = [bg, panel, panel2, sel, track];

  const bodyText = fit(base.h, sc * 0.5, dark ? 0.94 : 0.2, dir, atLeast(text, surfaces));
  const muted = fit(base.h, sc * 0.5, dark ? 0.76 : 0.45, dir, atLeast(text, surfaces));

  // The accent is used as text and link colour, and carries its own text.
  const accentTextFor = (hex: string) => {
    const light = lchToHex(0.985, 0.01, ah);
    const darkC = lchToHex(0.14, 0.02, ah);
    return contrastRatio(hex, light) >= contrastRatio(hex, darkC) ? light : darkC;
  };
  const accent = fit(ah, ac, dark ? 0.76 : 0.52, dir, (hex) => atLeast(text, surfaces)(hex) && contrastRatio(hex, accentTextFor(hex)) >= text + MARGIN);
  const accentText = accentTextFor(accent);
  const accentL = hexToLch(accent).l;
  const focus = fit(ah, ac, Math.min(1, Math.max(0, accentL + (dark ? 0.04 : -0.03))), dir, atLeast(high ? 4.5 : 3, surfaces));

  const border = fit(base.h, sc * 0.6, dark ? 0.3 : 0.84, dir, (hex) => contrastRatio(hex, panel) >= (high ? 3 : 1.25));
  const controlBorder = fit(base.h, sc * 0.6, dark ? 0.55 : 0.6, dir, atLeast(high ? 4.5 : 3, [bg, panel, panel2]));

  const status = (hueDeg: number, l: number, c: number) => fit(hueDeg, c, l, dir, atLeast(text, surfaces));
  const danger = status(STATUS_HUE.danger, dark ? 0.76 : 0.5, 0.17);
  const ok = status(STATUS_HUE.ok, dark ? 0.8 : 0.48, 0.16);
  const warnBg = lchToHex(dark ? 0.28 : 0.95, dark ? 0.05 : 0.07, STATUS_HUE.warn);
  const warnText = fit(STATUS_HUE.warn, 0.12, dark ? 0.9 : 0.4, dir, atLeast(text, [warnBg]));
  const onDangerLight = lchToHex(0.985, 0.01, STATUS_HUE.danger);
  const onDangerDark = lchToHex(0.14, 0.03, STATUS_HUE.danger);
  const onDanger = contrastRatio(danger, onDangerLight) >= contrastRatio(danger, onDangerDark) ? onDangerLight : onDangerDark;

  const event = fit(305, 0.15, dark ? 0.78 : 0.48, dir, atLeast(text, surfaces));
  const rule = fit(185, 0.11, dark ? 0.84 : 0.47, dir, atLeast(text, surfaces));

  // Scroll bars: thumb about 7:1 on the track (the same ratio as the dark theme), a stronger hover colour.
  const thumb = fit(base.h, sc * 0.5, dark ? 0.62 : 0.4, dir, atLeast(7, [track, bg]));
  const thumbHover = fit(base.h, sc * 0.5, hexToLch(thumb).l + dir * 0.06, dir, (hex) => minContrast(hex, [track, bg]) >= 9 + MARGIN);
  const line = fit(base.h, sc * 0.5, dark ? 0.3 : 0.84, dir, (hex) => contrastRatio(hex, track) >= 1.6);

  return {
    '--bg': bg,
    '--panel': panel,
    '--panel-2': panel2,
    '--text': bodyText,
    '--muted': muted,
    '--border': border,
    '--control-border': controlBorder,
    '--accent': accent,
    '--accent-text': accentText,
    '--focus': focus,
    '--danger': danger,
    '--on-danger': onDanger,
    '--warn-bg': warnBg,
    '--warn-text': warnText,
    '--ok': ok,
    '--sel': sel,
    '--event': event,
    '--rule': rule,
    '--scrim': dark ? 'rgba(0, 0, 0, 0.55)' : 'rgba(0, 0, 0, 0.35)',
    '--scroll-thumb': thumb,
    '--scroll-thumb-hover': thumbHover,
    '--scroll-track': track,
    '--sb-thumb': thumb,
    '--sb-hover': accent,
    '--sb-track': track,
    '--sb-line': line,
  };
}
