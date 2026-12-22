import { invoke } from '@tauri-apps/api/core';

import { getOrigin, isTauri } from '../api/transport';

/** The video player the person chose, or VLC at its usual place. Kept by the desktop shell. */
export interface PlayerInfo {
  path: string | null;
  /** Chosen by the person, as opposed to VLC found where it is usually installed. */
  chosen: boolean;
  exists: boolean;
  name: string | null;
}

export const NO_PLAYER: PlayerInfo = { path: null, chosen: false, exists: false, name: null };

/** The player is a program on this PC: only the desktop app has one. A browser opens the link itself. */
export const playerSettable = (): boolean => isTauri();

export async function getPlayer(): Promise<PlayerInfo> {
  return isTauri() ? await invoke<PlayerInfo>('player_get') : NO_PLAYER;
}

/** Save the program (a full path to an .exe), or null to go back to VLC. */
export async function setPlayer(path: string | null): Promise<PlayerInfo> {
  return invoke<PlayerInfo>('player_set', { path });
}

export type PlayResult = 'started' | 'no_player' | 'player_missing' | 'failed';

/**
 * Open a stream link (`createStreamLink`'s `url_path`) in the player. The link is a password for
 * some hours: it goes straight to the shell or the browser and is never logged, kept or shown.
 */
export async function startPlayer(urlPath: string): Promise<PlayResult> {
  if (!isTauri()) {
    const w = window.open(`${getOrigin()}${urlPath}`, '_blank', 'noopener,noreferrer');
    return w === null ? 'failed' : 'started';
  }
  try {
    await invoke('player_play', { urlPath });
    return 'started';
  } catch (e) {
    if (e === 'no_player') return 'no_player';
    if (e === 'player_missing') return 'player_missing';
    return 'failed';
  }
}
