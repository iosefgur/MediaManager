import { invoke } from '@tauri-apps/api/core';

import { isTauri } from '../api/transport';

/** What the screensaver needs. Stored by the Rust shell in a file in the user's local app folder. */
export interface SaverSettings {
  server: string;
  set_id: number | null;
  set_name: string;
  interval_sec: number;
  shuffle: boolean;
  all_monitors: boolean;
}

export const defaultSaverSettings: SaverSettings = {
  server: '',
  set_id: null,
  set_name: '',
  interval_sec: 10,
  shuffle: true,
  all_monitors: true,
};

export type LaunchMode = 'normal' | 'saver' | 'config' | 'preview';

/** Read stored settings text, tolerating anything: wrong types fall back to the defaults. */
export function parseSaverSettings(text: string | null | undefined): SaverSettings | null {
  if (!text) return null;
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    return null;
  }
  if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  const interval = Number(r['interval_sec']);
  return {
    server: typeof r['server'] === 'string' ? r['server'] : '',
    set_id: typeof r['set_id'] === 'number' && Number.isInteger(r['set_id']) ? r['set_id'] : null,
    set_name: typeof r['set_name'] === 'string' ? r['set_name'] : '',
    interval_sec: Number.isFinite(interval) ? Math.max(2, Math.min(300, Math.round(interval))) : defaultSaverSettings.interval_sec,
    shuffle: typeof r['shuffle'] === 'boolean' ? r['shuffle'] : defaultSaverSettings.shuffle,
    all_monitors: typeof r['all_monitors'] === 'boolean' ? r['all_monitors'] : defaultSaverSettings.all_monitors,
  };
}

const BROWSER_KEY = 'mm.saver.v1';

/** In a plain browser (tests, QA) the mode can be chosen with `?mode=saver` or `?mode=config`. */
export function launchModeFromQuery(search: string): LaunchMode {
  const mode = new URLSearchParams(search).get('mode');
  return mode === 'saver' ? 'saver' : mode === 'config' ? 'config' : 'normal';
}

export async function launchMode(): Promise<LaunchMode> {
  if (!isTauri()) return launchModeFromQuery(typeof location === 'undefined' ? '' : location.search);
  try {
    return (await invoke<LaunchMode>('launch_mode')) ?? 'normal';
  } catch {
    return 'normal';
  }
}

export async function saverSettingsGet(): Promise<SaverSettings | null> {
  if (!isTauri()) return parseSaverSettings(localStorage.getItem(BROWSER_KEY));
  return parseSaverSettings(await invoke<string | null>('saver_settings_get'));
}

export async function saverSettingsSet(settings: SaverSettings): Promise<void> {
  if (!isTauri()) {
    localStorage.setItem(BROWSER_KEY, JSON.stringify(settings));
    return;
  }
  await invoke('saver_settings_set', { json: JSON.stringify(settings) });
}

export interface SaverStatus {
  installed: boolean;
  /** Folder that holds FamilyPhotos.scr. */
  folder: string;
}

export async function saverStatus(): Promise<SaverStatus | null> {
  if (!isTauri()) return null;
  return invoke<SaverStatus>('saver_status');
}

export async function saverInstall(settings: SaverSettings): Promise<void> {
  await invoke('saver_install', { json: JSON.stringify(settings) });
}

export async function saverRemove(): Promise<void> {
  await invoke('saver_remove');
}

/** Close every screensaver window and quit. */
export async function saverExit(): Promise<void> {
  if (isTauri()) await invoke('saver_exit');
}
