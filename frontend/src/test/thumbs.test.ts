import { describe, expect, it, vi } from 'vitest';

import { ThumbLoader, UrlCache, type ThumbFetcher, type ThumbResult } from '../lib/thumbs';

const tick = () => new Promise((r) => setTimeout(r, 0));

function manual() {
  const calls: { id: number; signal: AbortSignal; resolve: (r: ThumbResult) => void }[] = [];
  const fetcher: ThumbFetcher = (id, _v, signal) =>
    new Promise((resolve, reject) => {
      signal.addEventListener('abort', () => reject(new DOMException('x', 'AbortError')));
      calls.push({ id, signal, resolve });
    });
  return { calls, fetcher };
}

describe('UrlCache', () => {
  it('frees the oldest URLs', () => {
    const revoked: string[] = [];
    const cache = new UrlCache(2, (u) => revoked.push(u));
    cache.set('a', 'ua');
    cache.set('b', 'ub');
    cache.get('a');
    cache.set('c', 'uc');
    expect(revoked).toEqual(['ub']);
    expect(cache.size).toBe(2);
  });
});

describe('ThumbLoader', () => {
  it('runs a limited number at once, newest first', async () => {
    const { calls, fetcher } = manual();
    const loader = new ThumbLoader(fetcher, new UrlCache(10, () => undefined), 2);
    [1, 2, 3, 4].forEach((id) => loader.request(id, 0, () => undefined));
    // The first two start at once; of the rest, the newest goes first.
    expect(calls.map((c) => c.id)).toEqual([1, 2]);
    calls[0]!.resolve({ state: 'ready', url: 'u1' });
    await tick();
    expect(calls.map((c) => c.id)).toEqual([1, 2, 4]);
  });

  it('drops queued requests that nobody waits for and aborts running ones', async () => {
    const { calls, fetcher } = manual();
    const loader = new ThumbLoader(fetcher, new UrlCache(10, () => undefined), 1);
    const cancelA = loader.request(1, 0, () => undefined);
    const cancelB = loader.request(2, 0, () => undefined);
    const cancelC = loader.request(3, 0, () => undefined);
    // 1 is running; 2 and 3 wait.
    expect(calls.map((c) => c.id)).toEqual([1]);
    cancelB();
    cancelC();
    expect(loader.stats()).toEqual({ queued: 0, running: 1 });
    cancelA();
    expect(calls[0]!.signal.aborted).toBe(true);
    await tick();
    expect(calls.length).toBe(1);
    expect(loader.stats()).toEqual({ queued: 0, running: 0 });
  });

  it('shares one request and uses the cache afterwards', async () => {
    const fetcher = vi.fn<ThumbFetcher>(async () => ({ state: 'ready', url: 'blob:1' }));
    const loader = new ThumbLoader(fetcher, new UrlCache(10, () => undefined), 2);
    const got: string[] = [];
    loader.request(7, 1, (r) => r.state === 'ready' && got.push(r.url));
    loader.request(7, 1, (r) => r.state === 'ready' && got.push(r.url));
    await tick();
    loader.request(7, 1, (r) => r.state === 'ready' && got.push(r.url));
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(got).toEqual(['blob:1', 'blob:1', 'blob:1']);
  });

  it('reports placeholders without caching them', async () => {
    const fetcher = vi.fn<ThumbFetcher>(async () => ({ state: 'not_ready' }));
    const loader = new ThumbLoader(fetcher, new UrlCache(10, () => undefined), 2);
    const states: string[] = [];
    loader.request(1, 0, (r) => states.push(r.state));
    await tick();
    loader.request(1, 0, (r) => states.push(r.state));
    await tick();
    expect(states).toEqual(['not_ready', 'not_ready']);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
});
