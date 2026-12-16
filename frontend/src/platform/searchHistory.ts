import { normalizeHistory } from '../lib/searchHistory';

/** Search history lives on this PC only, one list per server and account. */
const KEY = 'mm.searchhistory.v1';

export function historyScope(server: string, userId: number | string | null | undefined): string | null {
  return server && userId !== null && userId !== undefined ? `${server}|${userId}` : null;
}

function readAll(): Record<string, unknown> {
  try {
    const raw = localStorage.getItem(KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? (parsed as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

export function loadSearchHistory(scope: string | null): string[] {
  return scope ? normalizeHistory(readAll()[scope]) : [];
}

export function saveSearchHistory(scope: string | null, list: string[]): void {
  if (!scope) return;
  const all = readAll();
  if (list.length === 0) delete all[scope];
  else all[scope] = list;
  try {
    localStorage.setItem(KEY, JSON.stringify(all));
  } catch {
    // The history is optional.
  }
}
