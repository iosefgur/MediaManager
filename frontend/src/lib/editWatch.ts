/** Telling when an editor has written something we should offer to save. */

export interface WorkFile {
  path: string;
  name: string;
  size: number;
  modified_ms: number;
}

/** What each file looked like when the editor was started. */
export type Baseline = Record<string, { size: number; modified_ms: number }>;

export function snapshot(files: WorkFile[]): Baseline {
  const out: Baseline = {};
  for (const f of files) out[f.path] = { size: f.size, modified_ms: f.modified_ms };
  return out;
}

/** Files that are new or differ from the baseline. */
export function changedFiles(baseline: Baseline, files: WorkFile[]): WorkFile[] {
  return files.filter((f) => {
    const old = baseline[f.path];
    return !old || old.size !== f.size || old.modified_ms !== f.modified_ms;
  });
}

/** The file to offer: the most recently written. */
export function newest(files: WorkFile[]): WorkFile | null {
  let best: WorkFile | null = null;
  for (const f of files) if (!best || f.modified_ms > best.modified_ms || (f.modified_ms === best.modified_ms && f.name > best.name)) best = f;
  return best;
}

export const signature = (f: WorkFile): string => `${f.path}|${f.size}|${f.modified_ms}`;

export interface WatchState {
  /** Signature of the candidate seen on the last look. */
  seen: string | null;
  /** Looks in a row at which the candidate was unchanged. */
  steady: number;
  /** A candidate the person chose to keep editing past; not offered again unless it changes. */
  dismissed: string | null;
}

export const START: WatchState = { seen: null, steady: 0, dismissed: null };

/**
 * One look at the folder. A file is offered once it has stopped changing for two looks in a row
 * (editors write in several steps), and not if the person already said "keep editing" to exactly
 * this version of it.
 */
export function stepWatch(state: WatchState, baseline: Baseline, files: WorkFile[]): { state: WatchState; ready: WorkFile | null } {
  const candidate = newest(changedFiles(baseline, files));
  if (!candidate) return { state: { ...state, seen: null, steady: 0 }, ready: null };
  const sig = signature(candidate);
  const steady = sig === state.seen ? state.steady + 1 : 0;
  const next: WatchState = { ...state, seen: sig, steady };
  return { state: next, ready: steady >= 1 && sig !== state.dismissed ? candidate : null };
}

export function dismiss(state: WatchState, file: WorkFile): WatchState {
  return { ...state, dismissed: signature(file) };
}
