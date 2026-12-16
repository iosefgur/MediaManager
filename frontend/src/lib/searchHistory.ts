/** Searches the user submitted, newest first. Pure functions; storage is in platform/searchHistory.ts. */
export const HISTORY_MAX = 30;

const clean = (text: string): string => text.trim().replace(/\s+/g, ' ');
const same = (a: string, b: string): boolean => a.toLocaleLowerCase() === b.toLocaleLowerCase();

/** The list with `text` first; a repeat moves to the top instead of being listed twice. Blank text changes nothing. */
export function addSearch(list: string[], text: string): string[] {
  const entry = clean(text);
  if (!entry) return list;
  return [entry, ...list.filter((x) => !same(x, entry))].slice(0, HISTORY_MAX);
}

export function removeSearch(list: string[], text: string): string[] {
  return list.filter((x) => x !== text);
}

/** Entries that contain what is typed, in the same order. Typing nothing lists all of them. */
export function matchSearches(list: string[], typed: string): string[] {
  const needle = clean(typed).toLocaleLowerCase();
  if (!needle) return list;
  return list.filter((x) => x.toLocaleLowerCase().includes(needle));
}

/** Reads a stored value of unknown shape: strings only, no duplicates, at most `HISTORY_MAX`. */
export function normalizeHistory(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  let out: string[] = [];
  for (const v of [...value].reverse()) if (typeof v === 'string') out = addSearch(out, v.slice(0, 300));
  return out;
}
