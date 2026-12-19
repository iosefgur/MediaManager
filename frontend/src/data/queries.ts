import { withBusy } from '../lib/busy';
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
  /** Photos in the answer. */
  count: number;
  /** Photos found, which can be more than `count`; `count` from a server that sends no total. */
  total: number;
  /** There may be more than `total` (a server limit was reached). */
  totalIsMinimum: boolean;
  /** Photos that a weak match of meaning would add. */
  weakCount: number;
  /** The most photos asked for. */
  limit: number;
}

/** The most photos a search lists; its answer is one ranked page. */
export const SEARCH_LIMIT = 500;

type RawSearch = {
  items: unknown[];
  semantic_status: SemanticStatus;
  people?: { text: string; persons: { id: number; name: string }[]; person_count: number }[];
  other_words?: string;
  total?: number;
  total_is_minimum?: boolean;
  weak_count?: number;
};

function toInfo(query: string, limit: number, result: RawSearch): SearchInfo {
  // A server from before names in searches sends neither field.
  const reads = Array.isArray(result.people) && typeof result.other_words === 'string';
  return {
    query,
    status: result.semantic_status,
    reads,
    people: reads ? result.people!.map((p) => ({ text: p.text, persons: p.persons, personCount: p.person_count })) : [],
    otherWords: reads ? result.other_words! : query,
    count: result.items.length,
    total: typeof result.total === 'number' ? result.total : result.items.length,
    totalIsMinimum: result.total_is_minimum === true,
    weakCount: typeof result.weak_count === 'number' ? result.weak_count : 0,
    limit,
  };
}

/** Which names a query holds, without waiting for photos: a search with one result asked for. */
export async function readSearch(query: string, signal: AbortSignal, quiet = false): Promise<SearchInfo> {
  const request = call(api.POST('/search', { body: { query, limit: 1 }, signal }));
  const result = await (quiet ? request : withBusy(request));
  return toInfo(query, 1, result as RawSearch);
}

/** Search returns one ranked page, so there is no cursor. */
export function searchPage(
  query: string,
  filter: AssetFilter,
  sort: 'best' | 'taken_desc' | 'taken_asc',
  includeWeak: boolean,
  onResult: (info: SearchInfo) => void,
): FetchPage {
  return async (_cursor, signal) => {
    const result = await withBusy(
      call(api.POST('/search', { body: { query, filter: normalizeFilter(filter), limit: SEARCH_LIMIT, sort, ...(includeWeak ? { include_weak: true } : {}) }, signal })),
    );
    onResult(toInfo(query, SEARCH_LIMIT, result as RawSearch));
    return { items: result.items.map((i) => i.asset), next: null, prev: null };
  };
}

/** A list that is not known yet: it stays loading until the query changes (the request is then cancelled). */
export function waitingPage(): FetchPage {
  return (_cursor, signal) =>
    new Promise((_resolve, reject) => {
      const stop = () => reject(new DOMException('Aborted', 'AbortError'));
      if (signal.aborted) stop();
      else signal.addEventListener('abort', stop, { once: true });
    });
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
