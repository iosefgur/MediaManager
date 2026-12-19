import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../api/errors';
import type { SearchInfo } from '../data/queries';
import { QUIET_EVERY_MS, QUIET_LEAD_MS, useSearchRead } from '../data/searchRead';
import { useLive } from '../state/events';

const readSearch = vi.hoisted(() => vi.fn());
vi.mock('../data/queries', () => ({ readSearch }));

function info(query: string, people: { text: string; persons: { id: number; name: string }[] }[], otherWords = ''): SearchInfo {
  return {
    query,
    status: 'not_needed',
    people: people.map((p) => ({ ...p, personCount: p.persons.length })),
    reads: true,
    otherWords,
    count: 1,
    total: 1,
    totalIsMinimum: false,
    weakCount: 0,
    limit: 1,
  };
}

const KEYWORD = info('fossils', [], 'fossils');
const NAMES = info('Dana', [{ text: 'Dana', persons: [{ id: 7, name: 'Dana Test' }] }]);

/** An answer that waits until `release` is called and honours the abort signal. */
function pending(value: SearchInfo) {
  let release: () => void = () => undefined;
  const promise = (signal: AbortSignal) =>
    new Promise<SearchInfo>((resolve, reject) => {
      release = () => resolve(value);
      signal.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')));
    });
  return { promise, release: () => release() };
}

async function flush() {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(0);
  });
}
async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}
function people(n: number) {
  act(() => {
    for (let i = 0; i < n; i++) useLive.setState((s) => ({ peopleEpoch: s.peopleEpoch + 1 }));
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  readSearch.mockReset();
  useLive.setState({ peopleEpoch: 0, epoch: 0, connection: 'live' });
});
afterEach(() => vi.useRealTimers());

describe('search read while people change', () => {
  it('keeps a keyword read through 20 person events and reads once more, quietly', async () => {
    readSearch.mockResolvedValue(KEYWORD);
    const { result } = renderHook(() => useSearchRead('fossils', true));
    expect(result.current.kind).toBe('reading');
    await flush();
    expect(result.current.kind).toBe('results');
    const first = result.current;
    const kinds: string[] = [];
    for (let i = 0; i < 20; i++) {
      people(1);
      await advance(100);
      kinds.push(result.current.kind);
      expect(result.current).toBe(first);
    }
    expect(kinds.every((k) => k === 'results')).toBe(true);
    expect(readSearch).toHaveBeenCalledTimes(1);
    await advance(QUIET_LEAD_MS);
    expect(readSearch).toHaveBeenCalledTimes(2);
    expect(result.current).toBe(first);
  });

  it('keeps a names read and the identity of its IDs', async () => {
    readSearch.mockResolvedValue(NAMES);
    const { result } = renderHook(() => useSearchRead('Dana', true));
    await flush();
    expect(result.current.kind).toBe('names');
    const first = result.current;
    people(20);
    expect(result.current).toBe(first);
    expect(readSearch).toHaveBeenCalledTimes(1);
    await advance(QUIET_LEAD_MS);
    expect(readSearch).toHaveBeenCalledTimes(2);
    expect(result.current).toBe(first);
    expect(result.current.personAny).toBe(first.personAny);
  });

  it('picks up a rename with the quiet re-read and keeps the ID list identity', async () => {
    readSearch.mockResolvedValueOnce(NAMES);
    const { result } = renderHook(() => useSearchRead('Dana', true));
    await flush();
    const ids = result.current.personAny;
    readSearch.mockResolvedValue(info('Dana', [{ text: 'Dana', persons: [{ id: 7, name: 'Dana Renamed' }] }]));
    people(1);
    await advance(QUIET_LEAD_MS);
    expect(result.current.kind).toBe('names');
    expect(result.current.info?.people[0]?.persons[0]?.name).toBe('Dana Renamed');
    expect(result.current.personAny).toBe(ids);
  });

  it('picks up a new person and a change of kind', async () => {
    readSearch.mockResolvedValueOnce(KEYWORD);
    const { result } = renderHook(() => useSearchRead('Dana', true));
    await flush();
    expect(result.current.kind).toBe('results');
    readSearch.mockResolvedValue(NAMES);
    people(1);
    await advance(QUIET_LEAD_MS);
    expect(result.current.kind).toBe('names');
    expect(result.current.personAny).toEqual([[7]]);
  });

  it('does not starve: events faster than the answer do not abort the re-read, and runs are 15 s apart', async () => {
    readSearch.mockResolvedValueOnce(KEYWORD);
    const { result } = renderHook(() => useSearchRead('Dana', true));
    await flush();
    const slow = pending(NAMES);
    readSearch.mockImplementationOnce((_q: string, signal: AbortSignal) => slow.promise(signal));
    people(1);
    await advance(QUIET_LEAD_MS);
    expect(readSearch).toHaveBeenCalledTimes(2);
    for (let i = 0; i < 10; i++) {
      people(1);
      await advance(500);
    }
    expect(readSearch).toHaveBeenCalledTimes(2); // no second request while one is on its way
    await act(async () => slow.release());
    await flush();
    expect(result.current.kind).toBe('names'); // the answer was applied, not aborted
    readSearch.mockResolvedValue(NAMES);
    await advance(5000); // 10 s after the run started: still inside the 15 s
    expect(readSearch).toHaveBeenCalledTimes(2);
    await advance(QUIET_EVERY_MS - 10000 + 1000);
    expect(readSearch).toHaveBeenCalledTimes(3); // the trailing run for the events during the answer
  });

  it('shows reading for a new search text, and the old quiet re-read does not win', async () => {
    readSearch.mockResolvedValueOnce(KEYWORD);
    const { result, rerender } = renderHook(({ q }) => useSearchRead(q, true), { initialProps: { q: 'fossils' } });
    await flush();
    const old = pending(NAMES);
    readSearch.mockImplementationOnce((_q: string, signal: AbortSignal) => old.promise(signal));
    people(1);
    await advance(QUIET_LEAD_MS);
    const fresh = info('shells', [], 'shells');
    readSearch.mockResolvedValue(fresh);
    rerender({ q: 'shells' });
    expect(result.current.kind).toBe('reading');
    await act(async () => old.release());
    await flush();
    expect(result.current.kind).toBe('results');
    expect(result.current.info?.query).toBe('shells');
  });

  it('shows reading again after the search is disabled and enabled', async () => {
    readSearch.mockResolvedValue(KEYWORD);
    const { result, rerender } = renderHook(({ on }) => useSearchRead('fossils', on), { initialProps: { on: true } });
    await flush();
    rerender({ on: false });
    expect(result.current.kind).toBe('none');
    rerender({ on: true });
    expect(result.current.kind).toBe('reading');
    await flush();
    expect(result.current.kind).toBe('results');
  });

  it('keeps the read when a quiet re-read fails', async () => {
    readSearch.mockResolvedValueOnce(NAMES);
    const { result } = renderHook(() => useSearchRead('Dana', true));
    await flush();
    const first = result.current;
    readSearch.mockRejectedValue(new ApiError('network', 0, 'down'));
    people(1);
    await advance(QUIET_LEAD_MS);
    expect(readSearch).toHaveBeenCalledTimes(2);
    expect(result.current).toBe(first);
  });

  it('retries a failed first read', async () => {
    readSearch.mockRejectedValueOnce(new ApiError('network', 0, 'down'));
    const { result } = renderHook(() => useSearchRead('Dana', true));
    await flush();
    expect(result.current).toMatchObject({ kind: 'results', info: null });
    readSearch.mockResolvedValue(NAMES);
    await advance(2100);
    expect(readSearch).toHaveBeenCalledTimes(2);
    expect(result.current.kind).toBe('names');
  });
});
