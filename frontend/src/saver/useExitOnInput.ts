import { useEffect } from 'react';

/** Mouse movement smaller than this many pixels does not end the screensaver. */
export const MOVE_LIMIT = 30;
/** Windows sends a stray mouse event when it starts a screensaver. */
export const ARM_DELAY_MS = 600;

/** True when the pointer has moved far enough from where it first was. */
export function movedFar(start: { x: number; y: number }, now: { x: number; y: number }, limit = MOVE_LIMIT): boolean {
  return Math.hypot(now.x - start.x, now.y - start.y) > limit;
}

/** Calls `exit` on any key, click, touch, wheel turn or significant mouse move. */
export function useExitOnInput(exit: () => void): void {
  useEffect(() => {
    const armedAt = Date.now() + ARM_DELAY_MS;
    let start: { x: number; y: number } | null = null;
    let done = false;
    const leave = () => {
      if (done || Date.now() < armedAt) return;
      done = true;
      exit();
    };
    const onMove = (e: MouseEvent) => {
      const here = { x: e.screenX, y: e.screenY };
      if (!start) {
        start = here;
        return;
      }
      if (movedFar(start, here)) leave();
    };
    const events = ['keydown', 'mousedown', 'touchstart', 'wheel', 'pointerdown'] as const;
    for (const ev of events) window.addEventListener(ev, leave, true);
    window.addEventListener('mousemove', onMove, true);
    return () => {
      for (const ev of events) window.removeEventListener(ev, leave, true);
      window.removeEventListener('mousemove', onMove, true);
    };
  }, [exit]);
}
