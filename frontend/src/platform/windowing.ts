import { invoke } from '@tauri-apps/api/core';

import { isTauri } from '../api/transport';

/** Real full screen: the desktop app asks the Rust shell, a plain browser uses the Fullscreen API. */
export async function setFullscreen(on: boolean): Promise<boolean> {
  try {
    if (isTauri()) {
      await invoke('window_set_fullscreen', { on });
      return on;
    }
    if (on && !document.fullscreenElement) await document.documentElement.requestFullscreen();
    else if (!on && document.fullscreenElement) await document.exitFullscreen();
    return !!document.fullscreenElement;
  } catch {
    return false;
  }
}

export async function isFullscreen(): Promise<boolean> {
  try {
    return isTauri() ? await invoke<boolean>('window_is_fullscreen') : !!document.fullscreenElement;
  } catch {
    return false;
  }
}
