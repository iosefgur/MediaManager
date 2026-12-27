import { act, render, renderHook, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { AssetSummary, Status } from '../api/types';
import { Dialog } from '../components/Dialog';
import { TagChip } from '../components/InfoPanel';
import { StatusBar } from '../components/StatusBar';
import { Thumb } from '../components/Thumb';
import { usePager, type Page } from '../data/pager';
import { useLive } from '../state/events';

const asset = (id: number, over: Partial<AssetSummary> = {}): AssetSummary => ({
  id,
  asset_type: 'image',
  duration_ms: null,
  playback: null,
  width: 10,
  height: 10,
  taken_at: '2024-01-01T00:00:00',
  taken_precision: 'day',
  edit_version: 0,
  previews_ready: true,
  read_error: null,
  is_favourite: false,
  rating: null,
  probable_person_ids: [],
  ...over,
});

vi.mock('../data/images', () => ({
  thumbs: { cached: () => undefined, request: vi.fn(() => () => undefined) },
}));

describe('Thumb', () => {
  it('shows an unreadable placeholder and does not ask for a picture', async () => {
    const { thumbs } = await import('../data/images');
    render(<Thumb asset={asset(1, { read_error: 'corrupt_image', previews_ready: false })} />);
    expect(screen.getByText('Cannot be read')).toBeInTheDocument();
    expect(thumbs.request).not.toHaveBeenCalled();
  });
  it('shows the preview placeholder while previews are not ready', () => {
    render(<Thumb asset={asset(2, { previews_ready: false })} />);
    expect(screen.getByText('Preview is being made')).toBeInTheDocument();
  });
});

describe('TagChip', () => {
  const base = { tag_id: 1, name: 'קיץ', kind: 'general' as const, source: 'human' as const, status: 'confirmed' as const };
  it('marks event and rule tags differently from people tags', () => {
    const { container, rerender } = render(<ul><TagChip tag={{ ...base, kind: 'event', source: 'rule', status: 'auto' }} onReject={() => undefined} onConfirm={() => undefined} /></ul>);
    const li = container.querySelector('li')!;
    expect(li).toHaveClass('kind-event', 'src-rule', 'unconfirmed');
    rerender(<ul><TagChip tag={base} onReject={() => undefined} onConfirm={() => undefined} /></ul>);
    expect(container.querySelector('li')).toHaveClass('src-human');
    expect(container.querySelector('li')).not.toHaveClass('unconfirmed');
  });
  it('lets people reject an event tag and shows Hebrew with automatic direction', async () => {
    const reject = vi.fn();
    render(<ul><TagChip tag={{ ...base, kind: 'event', source: 'rule', status: 'auto' }} onReject={reject} onConfirm={() => undefined} /></ul>);
    expect(screen.getByText('קיץ')).toHaveAttribute('dir', 'auto');
    await userEvent.click(screen.getByRole('button', { name: /Reject tag קיץ/ }));
    expect(reject).toHaveBeenCalled();
  });
});

describe('StatusBar', () => {
  const status = (worker_online: boolean): Status => ({ worker_online, worker_last_seen_at: null, library_available: true, unavailable_source_ids: [], library_writable: false, map_available: false, video_tools_available: true, gemini_enabled: false, open_questions: 0 });
  beforeEach(() => useLive.setState({ connection: 'live', status: status(false), jobs: { queued: 0, running: 0, failed: 0 }, scan: null }));
  it('says clearly that the AI worker is off and that browsing still works', () => {
    render(<StatusBar />);
    expect(screen.getByText(/AI worker off/)).toBeInTheDocument();
    expect(screen.getByText(/Browsing and editing work/)).toBeInTheDocument();
  });
  it('shows reconnecting with the wait', () => {
    useLive.setState({ connection: 'waiting', retryInSeconds: 4 });
    render(<StatusBar />);
    expect(screen.getByText('Reconnecting in 4 s')).toBeInTheDocument();
  });
  it('shows the worker as on', () => {
    useLive.setState({ status: status(true) });
    render(<StatusBar />);
    expect(screen.getByText('AI worker on')).toBeInTheDocument();
  });
});

describe('Dialog', () => {
  it('closes on Escape and moves focus inside', async () => {
    const close = vi.fn();
    render(
      <Dialog title="Hello" onClose={close}>
        <input aria-label="name" />
      </Dialog>,
    );
    expect(screen.getByRole('dialog', { name: 'Hello' })).toBeInTheDocument();
    expect(screen.getByLabelText('name')).toHaveFocus();
    await userEvent.keyboard('{Escape}');
    expect(close).toHaveBeenCalled();
  });
});

describe('usePager', () => {
  const page = (ids: number[], next: string | null): Page => ({ items: ids.map((i) => asset(i)), next, prev: null });

  it('pages with cursors and stops at the end', async () => {
    const fetchPage = vi.fn(async (cursor: string | null) => (cursor === null ? page([1, 2], 'c1') : page([3], null)));
    const { result } = renderHook(() => usePager('k', fetchPage, 0));
    await waitFor(() => expect(result.current.items.length).toBe(2));
    expect(result.current.hasMore).toBe(true);
    act(() => result.current.loadMore());
    await waitFor(() => expect(result.current.items.map((i) => i.id)).toEqual([1, 2, 3]));
    expect(result.current.hasMore).toBe(false);
    expect(fetchPage.mock.calls.map((c) => c[0])).toEqual([null, 'c1']);
  });

  it('cancels the old request and starts over when the query changes', async () => {
    const signals: AbortSignal[] = [];
    const fetchPage = vi.fn(
      (_c: string | null, signal: AbortSignal) =>
        new Promise<Page>((resolve) => {
          signals.push(signal);
          if (signals.length > 1) resolve(page([9], null));
        }),
    );
    const { result, rerender } = renderHook(({ k }) => usePager(k, fetchPage, 0), { initialProps: { k: 'a' } });
    rerender({ k: 'b' });
    expect(signals[0]!.aborted).toBe(true);
    await waitFor(() => expect(result.current.items.map((i) => i.id)).toEqual([9]));
  });

  it('keeps the photos on screen while a quiet reload runs', async () => {
    let calls = 0;
    const fetchPage = vi.fn(async () => page(calls++ === 0 ? [1, 2] : [1, 2, 5], null));
    const { result, rerender } = renderHook(({ n }) => usePager('k', fetchPage, n), { initialProps: { n: 0 } });
    await waitFor(() => expect(result.current.items.length).toBe(2));
    rerender({ n: 1 });
    expect(result.current.items.length).toBe(2);
    await waitFor(() => expect(result.current.items.length).toBe(3));
  });

  it('patches one item without a reload', async () => {
    const fetchPage = vi.fn(async () => page([1, 2], null));
    const { result } = renderHook(() => usePager('k', fetchPage, 0));
    await waitFor(() => expect(result.current.items.length).toBe(2));
    act(() => result.current.patch(2, { rating: 4 }));
    expect(result.current.items[1]!.rating).toBe(4);
    expect(fetchPage).toHaveBeenCalledTimes(1);
  });
});
