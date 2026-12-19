import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const post = vi.hoisted(() => vi.fn());
vi.mock('../api/client', () => ({ api: { POST: post, GET: vi.fn() }, call: (p: Promise<unknown>) => p }));

import { BUSY_CLASS, BUSY_DELAY_MS, beginBusy, withBusy } from '../lib/busy';
import { readSearch, searchPage } from '../data/queries';

const on = () => document.documentElement.classList.contains(BUSY_CLASS);
const empty = { items: [], semantic_status: 'used' };
const defer = () => {
  let resolve!: (v: unknown) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise((a, b) => ((resolve = a), (reject = b)));
  return { promise, resolve, reject };
};
const page = () => searchPage('sea', {}, 'best', false, () => undefined);

beforeEach(() => {
  vi.useFakeTimers();
  post.mockReset();
});
afterEach(() => {
  vi.useRealTimers();
});

describe('busy cursor for searches', () => {
  it('shows only after the delay and goes when the search succeeds', async () => {
    const d = defer();
    post.mockReturnValue(d.promise);
    const run = page()(null, new AbortController().signal, undefined as never);
    await vi.advanceTimersByTimeAsync(BUSY_DELAY_MS - 1);
    expect(on()).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    expect(on()).toBe(true);
    d.resolve(empty);
    await run;
    expect(on()).toBe(false);
  });

  it('never shows for a fast search', async () => {
    post.mockResolvedValue(empty);
    await page()(null, new AbortController().signal, undefined as never);
    await vi.advanceTimersByTimeAsync(1000);
    expect(on()).toBe(false);
  });

  it('goes when the search fails or is aborted', async () => {
    const d = defer();
    post.mockReturnValue(d.promise);
    const run = page()(null, new AbortController().signal, undefined as never).catch(() => 'failed');
    await vi.advanceTimersByTimeAsync(BUSY_DELAY_MS);
    expect(on()).toBe(true);
    d.reject(new Error('boom'));
    expect(await run).toBe('failed');
    expect(on()).toBe(false);

    const c = new AbortController();
    const e = defer();
    post.mockReturnValue(e.promise);
    const second = readSearch('sea', c.signal).catch(() => 'aborted');
    await vi.advanceTimersByTimeAsync(BUSY_DELAY_MS);
    expect(on()).toBe(true);
    c.abort();
    e.reject(new DOMException('Aborted', 'AbortError'));
    expect(await second).toBe('aborted');
    expect(on()).toBe(false);
  });

  it('stays on while a replacing search runs, and goes when the last one ends', async () => {
    const a = beginBusy();
    await vi.advanceTimersByTimeAsync(BUSY_DELAY_MS);
    const b = beginBusy();
    a();
    a();
    expect(on()).toBe(true);
    b();
    expect(on()).toBe(false);
    await withBusy(Promise.resolve(1));
  });

  it('is not shown by a quiet background check', async () => {
    const d = defer();
    post.mockReturnValue(d.promise);
    const run = readSearch('sea', new AbortController().signal, true);
    await vi.advanceTimersByTimeAsync(BUSY_DELAY_MS * 4);
    expect(on()).toBe(false);
    d.resolve({ items: [], semantic_status: 'used', people: [], other_words: 'sea' });
    await run;
    expect(on()).toBe(false);
  });

  it('is shown for the non-quiet name read', async () => {
    const d = defer();
    post.mockReturnValue(d.promise);
    const run = readSearch('sea', new AbortController().signal);
    await vi.advanceTimersByTimeAsync(BUSY_DELAY_MS);
    expect(on()).toBe(true);
    d.resolve(empty);
    await run;
    expect(on()).toBe(false);
  });
});
