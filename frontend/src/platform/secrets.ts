import { invoke } from '@tauri-apps/api/core';

import { isTauri } from '../api/transport';

/**
 * The session token goes to the operating system's credential store through the Rust shell.
 * Outside the desktop app (tests, development in a browser) it is kept in memory only, so it never
 * reaches localStorage.
 */
let memoryToken: string | null = null;

export async function loadToken(): Promise<string | null> {
  if (!isTauri()) return memoryToken;
  return (await invoke<string | null>('token_get')) ?? null;
}

export async function saveToken(token: string): Promise<void> {
  if (!isTauri()) {
    memoryToken = token;
    return;
  }
  await invoke('token_set', { token });
}

export async function clearToken(): Promise<void> {
  memoryToken = null;
  if (isTauri()) await invoke('token_delete');
}
