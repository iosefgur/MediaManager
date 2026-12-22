/** The highest scan the person has been told about, kept per server and user on this device. */
const KEY = 'mm.scanseen.v1';

function load(): Record<string, number> {
  try {
    const parsed = JSON.parse(localStorage.getItem(KEY) ?? '{}') as unknown;
    return typeof parsed === 'object' && parsed !== null ? (parsed as Record<string, number>) : {};
  } catch {
    return {};
  }
}

export function scanSeenKey(server: string, userId: number): string {
  return `${server.replace(/\/+$/, '')}|${userId}`;
}

/** Null when nothing is remembered (the first start). */
export function loadScanSeen(key: string): number | null {
  const v = load()[key];
  return typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : null;
}

/** Only ever moves up. */
export function saveScanSeen(key: string, through: number): void {
  const all = load();
  const old = all[key];
  if (typeof old === 'number' && old >= through) return;
  all[key] = through;
  try {
    localStorage.setItem(KEY, JSON.stringify(all));
  } catch {
    // Not critical: the notice may show once more.
  }
}
