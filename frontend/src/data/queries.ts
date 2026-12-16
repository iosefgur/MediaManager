import { api, call } from '../api/client';
import { ServerTooOldError } from '../api/errors';
import type { AssetFilter, AssetSort, AssetSummary } from '../api/types';
import { normalizeFilter } from '../lib/filter';
import type { FetchPage } from './pager';

export const PAGE_SIZE = 200;

export function browsePage(filter: AssetFilter, sort: AssetSort): FetchPage {
  return async (cursor, signal, start) => {
    const page = await call(
      api.POST('/assets/query', {
        // A cursor and a start never go together; the cursor knows its direction.
        body: { filter: normalizeFilter(filter), sort, limit: PAGE_SIZE, ...(cursor ? { cursor } : start ? { start } : {}) },
        signal,
      }),
    );
    // A server from before paging in both directions sends no `prev_cursor` and ignores `start`.
    if ((page as { prev_cursor?: unknown }).prev_cursor === undefined) throw new ServerTooOldError();
    if (start && 'asset_id' in start && page.items[0]?.id !== start.asset_id) throw new ServerTooOldError();
    return { items: page.items, next: page.next_cursor, prev: page.prev_cursor };
  };
}

export type SemanticStatus = 'used' | 'worker_offline' | 'timeout' | 'not_ready' | 'not_needed';

/** One name the server read in the query. With several persons the name fits all of them. */
export interface SearchedPerson {
  text: string;
  persons: { id: number; name: string }[];
  personCount: number;
}

/** What a search did, as the server reports it. `people` and `otherWords` are empty from an older server. */
export interface SearchInfo {
  query: string;
  status: SemanticStatus;
  people: SearchedPerson[];
  /** True when the server sent `people` and `other_words`; false for an older server. */
  reads: boolean;
  /** What was searched besides the names (the whole query from an older server). */
  otherWords: string;
  count: number;
}

/** Search returns one ranked page, so there is no cursor. */
export function searchPage(query: string, filter: AssetFilter, onResult: (info: SearchInfo) => void): FetchPage {
  return async (_cursor, signal) => {
    const result = await call(
      api.POST('/search', { body: { query, filter: normalizeFilter(filter), limit: 500 }, signal }),
    );
    // A server from before names in searches sends neither field.
    const raw = result as { people?: { text: string; persons: { id: number; name: string }[]; person_count: number }[]; other_words?: string };
    const reads = Array.isArray(raw.people) && typeof raw.other_words === 'string';
    onResult({
      query,
      status: result.semantic_status,
      reads,
      people: reads ? raw.people!.map((p) => ({ text: p.text, persons: p.persons, personCount: p.person_count })) : [],
      otherWords: reads ? raw.other_words! : query,
      count: result.items.length,
    });
    return { items: result.items.map((i) => i.asset), next: null, prev: null };
  };
}

/** Photos that look like one photo; one ranked page, no cursor. Works while the AI worker is off. */
export function similarPage(assetId: number): FetchPage {
  return async (_cursor, signal) => {
    const page = await call(api.GET('/assets/{id}/similar', { params: { path: { id: assetId }, query: { limit: 200 } }, signal }));
    return { items: page.items, next: null, prev: null };
  };
}

/** Files of each duplicate photo, remembered for display. */
export const duplicateFiles = new Map<number, number>();

export function duplicatesPage(): FetchPage {
  return async (cursor, signal) => {
    const page = await call(
      api.GET('/duplicates', { params: { query: { cursor: cursor ?? undefined, limit: 200 } }, signal }),
    );
    for (const row of page.items) duplicateFiles.set(row.asset.id, row.files.length);
    return { items: page.items.map((r) => r.asset), next: page.next_cursor, prev: null };
  };
}

/** Every photo of a listing, page by page, up to `cap` (for a slideshow of a whole set). */
export async function fetchAll(filter: AssetFilter, sort: AssetSort, cap = 5000): Promise<AssetSummary[]> {
  const out: AssetSummary[] = [];
  let cursor: string | null = null;
  const signal = new AbortController().signal;
  do {
    const page = await browsePage(filter, sort)(cursor, signal);
    out.push(...page.items);
    cursor = page.next;
  } while (cursor && out.length < cap);
  return out.slice(0, cap);
}
