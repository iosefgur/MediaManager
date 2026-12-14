/**
 * Timings for the viewer, in development builds only: `viewer.first_paint_ms` (something is on
 * screen) and `viewer.sharp_ms` (the 1600 px preview or better is). They are logged and kept in
 * `window.__mmMetrics` so a test can read them.
 */
export interface Metric {
  name: string;
  ms: number;
  id: number;
}

declare global {
  interface Window {
    __mmMetrics?: Metric[];
  }
}

export function logMetric(name: string, startedAt: number, id: number): void {
  if (!import.meta.env.DEV) return;
  const ms = Math.round(performance.now() - startedAt);
  (window.__mmMetrics ??= []).push({ name, ms, id });
  if (window.__mmMetrics.length > 500) window.__mmMetrics.shift();
  console.info(`${name}=${ms}`, { id });
}
