import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import type { AssetSummary } from '../api/types';

vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { POST: vi.fn(), GET: vi.fn(() => Promise.resolve({ data: { items: [] }, response: { ok: true } })) },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/images', () => ({ thumbs: { cached: () => undefined, request: vi.fn(() => () => undefined) } }));
vi.mock('../data/previews', () => ({ loadViewerImage: vi.fn(() => new Promise(() => undefined)) }));

import { Viewer } from '../components/Viewer';

const item = (id: number) => ({ id, asset_type: 'image', width: 10, height: 10, taken_at: null, taken_precision: null, edit_version: 0, previews_ready: true, read_error: null, is_favourite: false, rating: null }) as AssetSummary;
const noop = () => undefined;

describe('viewer across the edges of the loaded photos', () => {
  it('reads the page before the first photo when the first one is on screen, and keeps previous enabled', () => {
    const loadPrev = vi.fn();
    render(<Viewer items={[item(10), item(11)]} startId={10} hasMore={false} hasPrev loadPrev={loadPrev} loadMore={noop} onPatch={noop} onClose={noop} />);
    expect(loadPrev).toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Previous photo' })).toBeEnabled();
  });

  it('disables previous at the real start of the list', () => {
    render(<Viewer items={[item(10), item(11)]} startId={10} hasMore={false} loadMore={noop} onPatch={noop} onClose={noop} />);
    expect(screen.getByRole('button', { name: 'Previous photo' })).toBeDisabled();
  });

  it('waits for the earlier photos and then steps back to the one before', async () => {
    const seen: number[] = [];
    const loadPrev = vi.fn();
    const props = { startId: 10, hasMore: false, loadMore: noop, onPatch: noop, onClose: noop, onNavigate: (id: number) => void seen.push(id), loadPrev };
    const { rerender } = render(<Viewer items={[item(10), item(11)]} hasPrev {...props} />);
    await userEvent.click(screen.getByRole('button', { name: 'Previous photo' }));
    expect(seen.at(-1)).toBe(10);
    rerender(<Viewer items={[item(8), item(9), item(10), item(11)]} hasPrev {...props} />);
    await waitFor(() => expect(seen.at(-1)).toBe(9));
  });

  it('gives up stepping back when nothing lies above', async () => {
    const seen: number[] = [];
    const props = { startId: 10, hasMore: false, loadMore: noop, onPatch: noop, onClose: noop, onNavigate: (id: number) => void seen.push(id), loadPrev: noop };
    const { rerender } = render(<Viewer items={[item(10), item(11)]} hasPrev {...props} />);
    await userEvent.click(screen.getByRole('button', { name: 'Previous photo' }));
    rerender(<Viewer items={[item(10), item(11)]} hasPrev={false} {...props} />);
    rerender(<Viewer items={[item(5), item(10), item(11)]} hasPrev={false} {...props} />);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Previous photo' })).toBeEnabled());
    expect(seen.at(-1)).toBe(10);
  });
});
