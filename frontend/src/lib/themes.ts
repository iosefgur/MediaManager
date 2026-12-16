/** Ready-made and saved themes: the data, its validation, names and how a choice becomes colours. No browser access here. */
import type { StringKey } from '../i18n/strings';
import { generateTheme, normalizeHex, type ContrastLevel, type ThemeMode, type ThemeSpec, type ThemeVars, type TintStrength } from './themeGen';

export const MAX_SAVED_THEMES = 50;
export const MAX_NAME = 40;

export type StandardTheme = 'auto' | 'light' | 'dark';

export interface SavedTheme {
  id: string;
  name: string;
  base: string;
  mode: ThemeMode;
  strength: TintStrength;
  /** Only "high" is stored. */
  contrast?: 'high';
}

export interface ReadyTheme {
  id: string;
  nameKey: StringKey;
  spec: ThemeSpec;
}

/** Ready-made themes. They are made by the generator, so a better generator improves them. */
export const READY_THEMES: readonly ReadyTheme[] = [
  { id: 'ready:midnight', nameKey: 'themeMidnight', spec: { base: '#2a4fd0', mode: 'dark', strength: 'strong' } },
  { id: 'ready:forest', nameKey: 'themeForest', spec: { base: '#2f8a52', mode: 'dark', strength: 'strong' } },
  { id: 'ready:sepia', nameKey: 'themeSepia', spec: { base: '#b07a38', mode: 'light', strength: 'strong' } },
  { id: 'ready:plum', nameKey: 'themePlum', spec: { base: '#8a3fa0', mode: 'dark', strength: 'strong' } },
  { id: 'ready:grey', nameKey: 'themeGrey', spec: { base: '#8c9098', mode: 'light', strength: 'little' } },
  { id: 'ready:contrast', nameKey: 'themeContrast', spec: { base: '#3a6df0', mode: 'dark', strength: 'none', contrast: 'high' as ContrastLevel } },
];

export const readyTheme = (id: string): ReadyTheme | undefined => READY_THEMES.find((r) => r.id === id);

const MODES: readonly string[] = ['dark', 'light'];
const STRENGTHS: readonly string[] = ['none', 'little', 'strong'];

export const cleanName = (name: string): string => name.trim().replace(/\s+/g, ' ');
const sameName = (a: string, b: string) => a.toLocaleLowerCase() === b.toLocaleLowerCase();

export type NameProblem = 'themeNameEmpty' | 'themeNameLong' | 'themeNameTaken';

/** Why a name cannot be used, or null. Unique ignoring case, also against the ready-made names. */
export function nameProblem(raw: string, saved: readonly SavedTheme[], ownId: string | null, readyNames: readonly string[] = []): NameProblem | null {
  const name = cleanName(raw);
  if (name.length === 0) return 'themeNameEmpty';
  if ([...name].length > MAX_NAME) return 'themeNameLong';
  if (saved.some((s) => s.id !== ownId && sameName(s.name, name)) || readyNames.some((r) => sameName(r, name))) return 'themeNameTaken';
  return null;
}

/** A saved theme from stored data, or null when it is broken. */
function validTheme(raw: unknown): SavedTheme | null {
  if (!raw || typeof raw !== 'object') return null;
  const r = raw as Record<string, unknown>;
  const base = typeof r['base'] === 'string' ? normalizeHex(r['base']) : null;
  if (typeof r['id'] !== 'string' || r['id'].length === 0 || r['id'].length > 64 || !r['id'].startsWith('my:')) return null;
  if (typeof r['name'] !== 'string' || !base) return null;
  if (typeof r['mode'] !== 'string' || !MODES.includes(r['mode'])) return null;
  if (typeof r['strength'] !== 'string' || !STRENGTHS.includes(r['strength'])) return null;
  const name = cleanName(r['name']);
  if (name.length === 0 || [...name].length > MAX_NAME) return null;
  const theme: SavedTheme = { id: r['id'], name, base, mode: r['mode'] as ThemeMode, strength: r['strength'] as TintStrength };
  if (r['contrast'] === 'high') theme.contrast = 'high';
  return theme;
}

/** Stored list to a safe list: broken entries, repeated ids or names and anything past the limit are dropped. */
export function normalizeSaved(raw: unknown): SavedTheme[] {
  if (!Array.isArray(raw)) return [];
  const out: SavedTheme[] = [];
  for (const item of raw) {
    const theme = validTheme(item);
    if (!theme) continue;
    if (out.some((o) => o.id === theme.id || sameName(o.name, theme.name))) continue;
    out.push(theme);
    if (out.length >= MAX_SAVED_THEMES) break;
  }
  return out;
}

export function newThemeId(): string {
  const rnd = typeof crypto !== 'undefined' && 'randomUUID' in crypto ? crypto.randomUUID().slice(0, 8) : Math.random().toString(36).slice(2, 10);
  return `my:${Date.now().toString(36)}${rnd}`;
}

/** "Name (2)", "Name (3)" ... that is free and still within the length limit. */
export function copyName(name: string, saved: readonly SavedTheme[], readyNames: readonly string[] = []): string {
  for (let n = 2; n < 1000; n++) {
    const suffix = ` (${n})`;
    const candidate = [...cleanName(name)].slice(0, MAX_NAME - suffix.length).join('').trimEnd() + suffix;
    if (nameProblem(candidate, saved, null, readyNames) === null) return candidate;
  }
  return cleanName(name).slice(0, MAX_NAME);
}

/** What the app should look like: a standard theme, or generated colours. */
export type Resolved =
  | { kind: 'standard'; theme: StandardTheme }
  | { kind: 'generated'; mode: ThemeMode; vars: ThemeVars; id: string };

export function resolveTheme(theme: StandardTheme, themeId: string | undefined, saved: readonly SavedTheme[]): Resolved {
  if (themeId) {
    const ready = readyTheme(themeId);
    if (ready) return { kind: 'generated', mode: ready.spec.mode, vars: generateTheme(ready.spec), id: themeId };
    const mine = saved.find((s) => s.id === themeId);
    if (mine) return { kind: 'generated', mode: mine.mode, vars: generateTheme(mine), id: themeId };
  }
  return { kind: 'standard', theme };
}

/** The look of one entry as small colours: background, panel, accent, text. */
export function swatchOf(spec: ThemeSpec): [string, string, string, string] {
  const v = generateTheme(spec);
  return [v['--bg'], v['--panel'], v['--accent'], v['--text']];
}

export const STANDARD_SWATCH: Record<StandardTheme, [string, string, string, string]> = {
  dark: ['#0f0f10', '#171718', '#6aa5ff', '#e8e8ea'],
  light: ['#f3f3f4', '#ffffff', '#1c58c9', '#19191b'],
  auto: ['#0f0f10', '#ffffff', '#6aa5ff', '#19191b'],
};
