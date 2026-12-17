import { useUi } from '../state/ui';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { AssetDetail, AssetSummary } from '../api/types';

const post = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { POST: post, GET: vi.fn(() => Promise.resolve({ data: { items: [] }, response: { ok: true } })) },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/images', () => ({ thumbs: { cached: () => undefined, request: vi.fn(() => () => undefined) } }));
vi.mock('../data/previews', () => ({ loadViewerImage: vi.fn(() => new Promise(() => undefined)) }));

import { InfoPanel } from '../components/InfoPanel';
import { GROUPS } from '../components/ShortcutsDialog';
import { Viewer } from '../components/Viewer';
import { savePrefs } from '../platform/prefs';

const detail = {
  id: 2,
  files: [],
  descriptions: [],
  faces: [],
  camera: {},
  location: null,
  width: 10,
  height: 10,
  byte_size: 1,
  mime_type: 'image/jpeg',
  taken_at: null,
  taken_precision: null,
  taken_source: null,
  read_error: null,
  tags: [
    { tag_id: 1, name: 'one', kind: 'general', source: 'human', status: 'confirmed' },
    { tag_id: 2, name: 'two', kind: 'general', source: 'human', status: 'confirmed' },
  ],
} as unknown as AssetDetail;

describe('removing a tag in the info panel', () => {
  beforeEach(() => {
    post.mockReset();
    post.mockResolvedValue({ data: { matched: 1, changed: 1, skipped: 0, change_id: 5 }, response: { ok: true } });
  });
  it('sends the clicked tag, and only it, as remove_tag_ids for this photo, then reloads', async () => {
    const changed = vi.fn();
    render(<InfoPanel asset={detail} onChanged={changed} tagInput={{ current: null }} />);
    await userEvent.click(screen.getByRole('button', { name: /Reject tag two/ }));
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
    expect(post).toHaveBeenCalledWith('/assets/bulk-tags', { body: { selection: { asset_ids: [2] }, add_tag_ids: [], remove_tag_ids: [2] } });
  });
});

describe('Fit to window (L)', () => {
  const item = { id: 2, asset_type: 'image', width: 10, height: 10, taken_at: null, taken_precision: null, edit_version: 0, previews_ready: true, read_error: null, is_favourite: false, rating: null } as AssetSummary;
  it('the L key and the button both fit to the window', async () => {
    render(<Viewer items={[item]} startId={2} hasMore={false} loadMore={() => undefined} onPatch={() => undefined} onClose={() => undefined} />);
    expect(screen.getByTestId('viewer-fit-window')).toHaveAttribute('aria-pressed', 'true');
    await userEvent.click(screen.getByTestId('viewer-fit-height'));
    expect(screen.getByTestId('viewer-fit-height')).toHaveAttribute('aria-pressed', 'true');
    await userEvent.keyboard('l');
    expect(screen.getByTestId('viewer-fit-window')).toHaveAttribute('aria-pressed', 'true');
    await userEvent.click(screen.getByTestId('viewer-fit-width'));
    await userEvent.click(screen.getByTestId('viewer-refit'));
    expect(screen.getByTestId('viewer-fit-window')).toHaveAttribute('aria-pressed', 'true');
  });
  it('is listed in the shortcuts', () => {
    expect(JSON.stringify(GROUPS)).toContain('keyRefit');
  });
});

describe('viewer layout', () => {
  it('the stage starts below the top bar, not under it', () => {
    const spy = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(40);
    const item = { id: 2, asset_type: 'image', width: 10, height: 10, taken_at: null, taken_precision: null, edit_version: 0, previews_ready: true, read_error: null, is_favourite: false, rating: null } as AssetSummary;
    render(<Viewer items={[item]} startId={2} hasMore={false} loadMore={() => undefined} onPatch={() => undefined} onClose={() => undefined} />);
    expect(screen.getByTestId('viewer-stage-area').style.insetBlockStart).toBe('60px');
    spy.mockRestore();
  });
  it('the stage ends above the filmstrip, not under it', () => {
    const spy = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(70);
    Element.prototype.scrollIntoView = () => undefined;
    savePrefs({ filmstrip: true });
    useUi.setState({ filmstrip: true });
    const item = { id: 2, asset_type: 'image', width: 10, height: 10, taken_at: null, taken_precision: null, edit_version: 0, previews_ready: true, read_error: null, is_favourite: false, rating: null } as AssetSummary;
    render(<Viewer items={[item]} startId={2} hasMore={false} loadMore={() => undefined} onPatch={() => undefined} onClose={() => undefined} />);
    expect(screen.getByTestId('viewer-stage-area').style.insetBlockEnd).toBe('70px');
    spy.mockRestore();
    useUi.setState({ filmstrip: false });
  });
});
