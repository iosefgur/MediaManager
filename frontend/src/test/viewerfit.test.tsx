import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import type { AssetSummary } from '../api/types';

const get = vi.hoisted(() => vi.fn());
const loadImage = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { POST: vi.fn(), GET: get },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/images', () => ({ thumbs: { cached: () => undefined, request: vi.fn(() => () => undefined) } }));
vi.mock('../data/previews', () => ({ loadViewerImage: loadImage }));
const listeners = vi.hoisted(() => new Set<(ids: number[]) => void>());
vi.mock('../state/events', async (orig) => ({
  ...(await orig<object>()),
  onAssetsChanged: (l: (ids: number[]) => void) => {
    listeners.add(l);
    return () => listeners.delete(l);
  },
}));
vi.mock('../data/decode', () => ({ isDecoded: () => true, ensureDecoded: () => Promise.resolve() }));

import { Viewer } from '../components/Viewer';
import { loadPrefs, savePrefs } from '../platform/prefs';

const item = (id: number) => ({ id, asset_type: 'image', width: 3000, height: 2000, taken_at: null, taken_precision: null, edit_version: 0, previews_ready: true, read_error: null, is_favourite: false, rating: null }) as AssetSummary;
const noop = () => undefined;
const props = { hasMore: false, loadMore: noop, onPatch: noop, onClose: noop };
const pressed = (m: string) => screen.getByTestId(`viewer-fit-${m}`).getAttribute('aria-pressed');
const percent = () => screen.getByTestId('viewer-zoom-percent').textContent;

beforeAll(() => {
  // jsdom has no layout: give the stage a size and the picture a natural size.
  vi.stubGlobal('ResizeObserver', class { observe() {} unobserve() {} disconnect() {} });
  Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => 1000 });
  Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get: () => 800 });
  Object.defineProperty(HTMLImageElement.prototype, 'naturalWidth', { configurable: true, get: () => 1500 });
  Object.defineProperty(HTMLImageElement.prototype, 'naturalHeight', { configurable: true, get: () => 1000 });
});

beforeEach(() => {
  localStorage.clear();
  get.mockReset();
  get.mockImplementation((_path: string, o: { params: { path: { id: number } } }) =>
    Promise.resolve({ data: { id: o.params.path.id, files: [], descriptions: [], faces: [], tags: [], camera: {}, location: null, width: 3000, height: 2000, read_error: null }, response: { ok: true } }),
  );
  loadImage.mockReset();
  loadImage.mockImplementation((id: number, _v: number, kind: string) => Promise.resolve({ state: 'ready', url: `blob:${kind}-${id}` }));
});
afterEach(() => vi.restoreAllMocks());

async function ready() {
  const img = await screen.findByTestId('viewer-image');
  fireEvent.load(img);
  await waitFor(() => expect(percent()).not.toBe(''));
}

describe('fit mode is per photo', () => {
  it('opens whole even when an old version saved another mode', async () => {
    localStorage.setItem('mm.prefs.v1', JSON.stringify({ fit: 'fill', fitUpscale: true }));
    render(<Viewer items={[item(1)]} startId={1} {...props} />);
    await ready();
    expect(pressed('window')).toBe('true');
    expect(pressed('fill')).toBe('false');
    expect(loadPrefs().fitUpscale).toBe(true);
    expect('fit' in loadPrefs()).toBe(false);
    expect('fit' in savePrefs({ thumbSize: 220 })).toBe(false);
    expect(localStorage.getItem('mm.prefs.v1')).not.toContain('"fit":');
  });

  it('a chosen mode is not saved, and the next photo opens whole with the zoom reset', async () => {
    render(<Viewer items={[item(1), item(2)]} startId={1} {...props} />);
    await ready();
    const whole = percent();
    await userEvent.click(screen.getByTestId('viewer-fit-width'));
    expect(pressed('width')).toBe('true');
    expect(localStorage.getItem('mm.prefs.v1') ?? '').not.toContain('width');
    await userEvent.click(screen.getByTestId('viewer-zoom-in'));
    expect(percent()).not.toBe(whole);
    await userEvent.click(screen.getByRole('button', { name: 'Next photo' }));
    // Already in the render after the step, before the new picture has loaded.
    expect(pressed('width')).toBe('false');
    expect(pressed('window')).toBe('true');
    await ready();
    expect(pressed('window')).toBe('true');
    expect(percent()).toBe(whole);
  });

  it('coming back to a photo opens it whole again', async () => {
    render(<Viewer items={[item(1), item(2)]} startId={1} {...props} />);
    await ready();
    await userEvent.click(screen.getByTestId('viewer-fit-fill'));
    expect(pressed('fill')).toBe('true');
    await userEvent.click(screen.getByRole('button', { name: 'Next photo' }));
    await userEvent.click(screen.getByRole('button', { name: 'Previous photo' }));
    expect(pressed('window')).toBe('true');
    expect(pressed('fill')).toBe('false');
  });

  it('swapping the preview for the full-size picture keeps the zoom', async () => {
    let full: (v: unknown) => void = noop;
    loadImage.mockImplementation((id: number, _v: number, kind: string) =>
      kind === 'full' ? new Promise((r) => (full = r)) : Promise.resolve({ state: 'ready', url: `blob:preview-${id}` }),
    );
    render(<Viewer items={[item(1)]} startId={1} {...props} />);
    await ready();
    for (let i = 0; i < 6; i += 1) await userEvent.click(screen.getByTestId('viewer-zoom-in'));
    await waitFor(() => expect(loadImage).toHaveBeenCalledWith(1, 0, 'full', expect.anything()));
    const before = percent();
    expect(Number(before!.replace('%', ''))).toBeGreaterThan(50);
    full({ state: 'ready', url: 'blob:full-1' });
    await waitFor(() => expect(screen.getByTestId('viewer-image').getAttribute('src')).toBe('blob:full-1'));
    expect(percent()).toBe(before);
  });
});

describe('info panel and the stage', () => {
  it('the stage gets the panel inset while info is open and loses it when closed', async () => {
    render(<Viewer items={[item(1)]} startId={1} {...props} />);
    const stage = screen.getByTestId('viewer-stage-area');
    expect(stage).not.toHaveAttribute('data-info');
    await userEvent.click(screen.getByTestId('viewer-info'));
    await screen.findByTestId('info-drawer');
    expect(stage).toHaveAttribute('data-info');
    await userEvent.click(screen.getByTestId('viewer-info'));
    expect(screen.queryByTestId('info-drawer')).toBeNull();
    expect(stage).not.toHaveAttribute('data-info');
  });

  it('keeps the inset while details of the next photo are still loading', async () => {
    get.mockImplementation((_p: string, o: { params: { path: { id: number } } }) =>
      o.params.path.id === 2
        ? new Promise(() => undefined)
        : Promise.resolve({ data: { id: 1, files: [], descriptions: [], faces: [], tags: [], camera: {}, location: null, width: 3000, height: 2000, read_error: null }, response: { ok: true } }),
    );
    render(<Viewer items={[item(1), item(2)]} startId={1} {...props} />);
    await userEvent.click(screen.getByTestId('viewer-info'));
    await screen.findByTestId('info-drawer');
    await userEvent.click(screen.getByRole('button', { name: 'Next photo' }));
    expect(screen.getByTestId('viewer-stage-area')).toHaveAttribute('data-info');
    expect(screen.getByTestId('info-drawer')).toBeInTheDocument();
  });

  it('gives the space back when the details cannot be read', async () => {
    get.mockImplementation(() => Promise.reject(new Error('boom')));
    render(<Viewer items={[item(1)]} startId={1} {...props} />);
    await userEvent.click(screen.getByTestId('viewer-info'));
    await waitFor(() => expect(screen.getByTestId('viewer-stage-area')).not.toHaveAttribute('data-info'));
    expect(screen.queryByTestId('info-drawer')).toBeNull();
  });

  it('keeps the panel when a reload of details already shown fails', async () => {
    render(<Viewer items={[item(1)]} startId={1} {...props} />);
    await userEvent.click(screen.getByTestId('viewer-info'));
    await screen.findByTestId('info-drawer');
    get.mockImplementation(() => Promise.reject(new Error('boom')));
    listeners.forEach((l) => l([1]));
    await waitFor(() => expect(get.mock.calls.length).toBeGreaterThan(1));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByTestId('viewer-stage-area')).toHaveAttribute('data-info');
    expect(screen.getByTestId('info-drawer')).toBeInTheDocument();
  });
});
