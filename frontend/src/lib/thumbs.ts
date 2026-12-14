export type ThumbResult =
  | { state: 'ready'; url: string }
  | { state: 'not_ready' }
  | { state: 'unreadable' }
  | { state: 'missing' }
  | { state: 'error' };

export type ThumbFetcher = (id: number, version: number, signal: AbortSignal) => Promise<ThumbResult>;

/** Keeps the most recent object URLs and frees the rest. */
export class UrlCache {
  private map = new Map<string, string>();
  constructor(
    private max: number,
    private revoke: (url: string) => void = (u) => URL.revokeObjectURL(u),
  ) {}
  get(key: string): string | undefined {
    const url = this.map.get(key);
    if (url !== undefined) {
      this.map.delete(key);
      this.map.set(key, url);
    }
    return url;
  }
  set(key: string, url: string): void {
    const old = this.map.get(key);
    if (old && old !== url) this.revoke(old);
    this.map.delete(key);
    this.map.set(key, url);
    while (this.map.size > this.max) {
      const [oldest, oldUrl] = this.map.entries().next().value as [string, string];
      this.map.delete(oldest);
      this.revoke(oldUrl);
    }
  }
  get size(): number {
    return this.map.size;
  }
  clear(): void {
    this.map.forEach((u) => this.revoke(u));
    this.map.clear();
  }
}

interface Entry {
  key: string;
  id: number;
  version: number;
  listeners: Set<(r: ThumbResult) => void>;
  controller: AbortController | null;
}

/**
 * Loads thumbnails a few at a time. The newest request goes first, because it is what the person
 * is looking at. A request nobody waits for any more is dropped, or aborted if already running.
 */
export class ThumbLoader {
  private queue: Entry[] = [];
  private running = new Map<string, Entry>();
  private known = new Map<string, Entry>();
  constructor(
    private fetcher: ThumbFetcher,
    private cache: UrlCache,
    private concurrency = 6,
  ) {}

  cached(id: number, version: number): string | undefined {
    return this.cache.get(`${id}:${version}`);
  }

  /** Returns a function that cancels interest in this thumbnail. */
  request(id: number, version: number, done: (r: ThumbResult) => void, background = false): () => void {
    const key = `${id}:${version}`;
    const hit = this.cache.get(key);
    if (hit) {
      done({ state: 'ready', url: hit });
      return () => undefined;
    }
    let entry = this.known.get(key);
    if (!entry) {
      entry = { key, id, version, listeners: new Set(), controller: null };
      this.known.set(key, entry);
      // Background (prefetch) requests wait behind everything the person can see.
      if (background) this.queue.unshift(entry);
      else this.queue.push(entry);
    } else if (!this.running.has(key) && !background) {
      this.queue = this.queue.filter((e) => e !== entry);
      this.queue.push(entry);
    }
    entry.listeners.add(done);
    this.pump();
    const mine = entry;
    return () => {
      mine.listeners.delete(done);
      if (mine.listeners.size > 0) return;
      if (this.running.has(mine.key)) mine.controller?.abort();
      else {
        this.queue = this.queue.filter((e) => e !== mine);
        this.known.delete(mine.key);
      }
    };
  }

  private pump(): void {
    while (this.running.size < this.concurrency && this.queue.length > 0) {
      const entry = this.queue.pop()!;
      entry.controller = new AbortController();
      this.running.set(entry.key, entry);
      void this.run(entry);
    }
  }

  private async run(entry: Entry): Promise<void> {
    let result: ThumbResult;
    try {
      result = await this.fetcher(entry.id, entry.version, entry.controller!.signal);
      if (result.state === 'ready') this.cache.set(entry.key, result.url);
    } catch (error) {
      if (entry.controller?.signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) {
        result = { state: 'error' };
        entry.listeners.clear();
      } else result = { state: 'error' };
    }
    this.running.delete(entry.key);
    this.known.delete(entry.key);
    [...entry.listeners].forEach((l) => l(result));
    this.pump();
  }

  stats(): { queued: number; running: number } {
    return { queued: this.queue.length, running: this.running.size };
  }
}
