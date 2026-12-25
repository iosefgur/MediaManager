import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { useToasts, toastError, toast } from '../state/toast';

describe('tile corners', () => {
  let css = '';
  let grid = '';
  beforeAll(async () => {
    const fs = (await import(/* @vite-ignore */ 'node:fs' as string)) as { readFileSync: (u: string, enc: string) => string };
    css = fs.readFileSync('src/styles.css', 'utf8');
    grid = fs.readFileSync('src/components/Grid.tsx', 'utf8');
  });
  const rule = (sel: string) => css.split('\n').filter((l: string) => l.startsWith(`${sel} {`)).join(' ');

  it('the copies badge sits at the bottom-end, with logical properties so RTL mirrors it', () => {
    const r = rule('.badge.copies');
    expect(r).toContain('inset-block-end: 4px');
    expect(r).toContain('inset-inline-end: 4px');
    expect(r).not.toContain('inset-block-start');
    expect(r).not.toMatch(/\b(left|right):/);
    expect(grid).toContain('data-testid="copies-badge"');
  });
  it('the date is lifted clear of the badge, and the length hides under the select circle on narrow tiles', () => {
    expect(rule('.cell.has-copies .cell-info')).toContain('padding-block-end');
    const hide = css.split('\n').find((l) => l.startsWith('.cell.narrow:hover .video-length')) ?? '';
    expect(hide).toContain('.cell.narrow.selected .video-length');
    expect(hide).toContain('.cell.narrow.active .video-length');
    expect(hide).toContain('display: none');
    expect(grid).toContain("width < 80 ? ' narrow'");
  });
  it('the copies badge steps aside for the select circle when the tile is small', () => {
    const hide = css.split('\n').find((l) => l.startsWith('.cell.crowded:hover .badge.copies')) ?? '';
    expect(hide).toContain('.cell.crowded.selected .badge.copies');
    expect(hide).toContain('.cell.crowded.active .badge.copies');
    expect(hide).toContain('display: none');
    expect(grid).toContain("width < 110 && height < 60 ? ' crowded'");
  });
});

describe('identical toasts collapse', () => {
  afterEach(() => {
    vi.useRealTimers();
    useToasts.setState({ toasts: [] });
  });
  it('shows one toast for repeated identical text and refreshes its timer', () => {
    vi.useFakeTimers();
    const msg = 'Cannot reach the server. Check the address and your network.';
    toastError(msg);
    toastError(msg);
    vi.advanceTimersByTime(6000);
    toastError(msg);
    expect(useToasts.getState().toasts).toHaveLength(1);
    vi.advanceTimersByTime(6000); // 12 s after the first, 6 s after the last
    expect(useToasts.getState().toasts).toHaveLength(1);
    vi.advanceTimersByTime(3000);
    expect(useToasts.getState().toasts).toHaveLength(0);
  });
  it('keeps different texts apart', () => {
    toast('a');
    toast('b');
    toast('a');
    expect(useToasts.getState().toasts.map((x) => x.text)).toEqual(['a', 'b']);
  });
});
