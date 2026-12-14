/**
 * Back and forward through the places the user has been. Changes that follow each other quickly
 * (typing in a filter, dragging a slider) replace the newest entry instead of adding to it.
 */
export interface NavEntry<T> {
  key: string;
  snapshot: T;
  /** Scroll position of the grid when the user left this entry. */
  scroll: number;
}

export class NavHistory<T> {
  private entries: NavEntry<T>[] = [];
  private index = -1;
  private lastAt: number | null = null;

  constructor(
    private readonly cap = 100,
    private readonly coalesceMs = 700,
  ) {}

  get size(): number {
    return this.entries.length;
  }
  get canBack(): boolean {
    return this.index > 0;
  }
  get canForward(): boolean {
    return this.index >= 0 && this.index < this.entries.length - 1;
  }
  current(): NavEntry<T> | undefined {
    return this.entries[this.index];
  }

  /** Note where the user is now. Returns true when the history changed. */
  record(key: string, snapshot: T, now: number, liveScroll: number): boolean {
    const here = this.entries[this.index];
    if (here && here.key === key) return false;
    const quick = this.lastAt !== null && now - this.lastAt < this.coalesceMs;
    this.lastAt = now;
    if (here && quick && this.index > 0 && this.index === this.entries.length - 1) {
      this.entries[this.index] = { key, snapshot, scroll: 0 };
      return true;
    }
    if (here) here.scroll = liveScroll;
    this.entries.length = this.index + 1;
    this.entries.push({ key, snapshot, scroll: 0 });
    if (this.entries.length > this.cap) this.entries.splice(0, this.entries.length - this.cap);
    this.index = this.entries.length - 1;
    return true;
  }

  back(liveScroll: number): NavEntry<T> | undefined {
    if (!this.canBack) return undefined;
    this.entries[this.index]!.scroll = liveScroll;
    this.index--;
    this.lastAt = null;
    return this.entries[this.index];
  }

  forward(liveScroll: number): NavEntry<T> | undefined {
    if (!this.canForward) return undefined;
    this.entries[this.index]!.scroll = liveScroll;
    this.index++;
    this.lastAt = null;
    return this.entries[this.index];
  }
}
