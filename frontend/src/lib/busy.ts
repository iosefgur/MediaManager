/**
 * Progress cursor for long searches. `beginBusy()` is called when a search request starts and returns
 * a release function (safe to call more than once). Only if a request is still open after `BUSY_DELAY_MS`
 * does the page get the class `busy-progress`, which shows `cursor: progress`; it goes when the last request is released.
 * It never blocks input. Quiet background checks must not call this.
 */
export const BUSY_DELAY_MS = 250;
export const BUSY_CLASS = 'busy-progress';

let open = 0;
let timer: ReturnType<typeof setTimeout> | undefined;

function root(): HTMLElement | null {
  return typeof document === 'undefined' ? null : document.documentElement;
}

export function beginBusy(): () => void {
  let released = false;
  open += 1;
  if (open === 1 && timer === undefined) {
    timer = setTimeout(() => {
      timer = undefined;
      if (open > 0) root()?.classList.add(BUSY_CLASS);
    }, BUSY_DELAY_MS);
  }
  return () => {
    if (released) return;
    released = true;
    open -= 1;
    if (open <= 0) {
      open = 0;
      clearTimeout(timer);
      timer = undefined;
      root()?.classList.remove(BUSY_CLASS);
    }
  };
}

/** Runs a promise as a busy request: the cursor follows it until it settles, fails or is aborted. */
export async function withBusy<T>(work: Promise<T>): Promise<T> {
  const done = beginBusy();
  try {
    return await work;
  } finally {
    done();
  }
}
