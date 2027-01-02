import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: post },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/people', async (orig) => ({ ...(await orig<object>()), useFaceImage: () => ({ url: null, failed: false }) }));

import type { Face } from '../api/types';
import { PeoplePanel } from '../components/PeoplePanel';
import { GROUPS } from '../components/ShortcutsDialog';
import { clampSize, groupRowHeight, LIST_FACE, PAGE_FACE, sampleCount, shownFaceSize, wheelSize } from '../lib/faceSize';
import { DEFAULT_FILTER } from '../lib/filter';
import { loadPrefs } from '../platform/prefs';
import { useBrowse } from '../state/browse';
import { useFaceSize } from '../state/faceSize';

const face = (id: number): Face =>
  ({ id, asset_id: id + 1000, box: { x: 0, y: 0, w: 1, h: 1 }, person_id: null, person_name: null, person_status: 'none', match_score: null, cluster_id: 7, video_ms: null, video_track: null, decided_by: null, revision: 1 }) as unknown as Face;
const groups = [1, 2, 3].map((id) => ({ id: id + 6, face_count: 9, photo_count: 5, sample_face_ids: [1, 2, 3, 4, 5, 6, 7, 8], suggestion: null }));

beforeEach(() => {
  get.mockReset();
  localStorage.clear();
  useFaceSize.setState({ list: LIST_FACE.initial, page: PAGE_FACE.initial });
  get.mockImplementation((path: string) => {
    if (path === '/face-clusters') return Promise.resolve({ data: { items: groups, next_cursor: null }, response: { ok: true } });
    if (path === '/faces') return Promise.resolve({ data: { items: [face(1), face(2)], next_cursor: null }, response: { ok: true } });
    return Promise.resolve({ data: { items: [], next_cursor: null }, response: { ok: true } });
  });
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
});

describe('face size steps', () => {
  it('wheel up makes faces larger, down smaller, one notch per 100', () => {
    expect(wheelSize(LIST_FACE, 48, -100).size).toBe(56);
    expect(wheelSize(LIST_FACE, 56, 100).size).toBe(48);
    expect(wheelSize(PAGE_FACE, 80, -100).size).toBe(96);
    expect(wheelSize(PAGE_FACE, 80, -300).size).toBe(128);
  });

  it('stops at the limits and answers at once when the wheel turns back', () => {
    expect(wheelSize(LIST_FACE, 160, -300)).toEqual({ size: 160, carry: 0 });
    expect(wheelSize(LIST_FACE, 48, 300).size).toBe(48);
    expect(wheelSize(PAGE_FACE, 256, -100).size).toBe(256);
    expect(wheelSize(PAGE_FACE, 80, 100).size).toBe(80);
    expect(clampSize(PAGE_FACE, 9999)).toBe(256);
    expect(clampSize(LIST_FACE, 1)).toBe(48);
  });

  it('adds up small trackpad movements', () => {
    let size = 80;
    let carry = 0;
    for (let i = 0; i < 4; i++) ({ size, carry } = wheelSize(PAGE_FACE, size, -30, carry));
    expect(size).toBe(96);
  });

  it('row height follows the face size and the sample count follows the width', () => {
    expect(groupRowHeight(48)).toBe(64);
    expect(groupRowHeight(160)).toBe(176);
    expect(sampleCount(0, 48, 8)).toBe(4);
    expect(sampleCount(600, 48, 8)).toBe(8);
    expect(sampleCount(600, 48, 6)).toBe(6);
    expect(sampleCount(600, 48, 2)).toBe(2);
    // The sidebar (260 px): only whole faces; never fewer than one, never a sliver.
    expect(sampleCount(260, 48, 8)).toBe(3);
    expect(sampleCount(260, 160, 8)).toBe(1);
    expect(sampleCount(100, 160, 8)).toBe(1);
    for (const face of [48, 72, 100, 160]) for (const w of [200, 260, 400]) {
      const n = sampleCount(w, face, 8);
      expect(n === 1 || n * face + (n - 1) * 3 <= w - 80).toBe(true);
    }
    // A page of faces never gets wider than its grid.
    expect(shownFaceSize(256, 240)).toBe(236);
    expect(shownFaceSize(80, 240)).toBe(80);
    expect(shownFaceSize(256, 0)).toBe(256);
  });
});

describe('Ctrl+wheel in People', () => {
  it('the group list: rows grow and the size is saved', async () => {
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await screen.findAllByTestId('group-card');
    const list = screen.getByLabelText('Groups of unnamed faces') as HTMLElement;
    const second = () => list.querySelector<HTMLElement>('[data-index="1"]')!;
    expect(second().style.transform).toBe('translateY(64px)');
    fireEvent.wheel(list, { ctrlKey: true, deltaY: -100 });
    expect(list.style.getPropertyValue('--group-face')).toBe('56px');
    expect(second().style.transform).toBe('translateY(72px)');
    expect(loadPrefs().listFace).toBe(56);
    // A plain wheel changes nothing.
    fireEvent.wheel(list, { deltaY: -100 });
    expect(useFaceSize.getState().list).toBe(56);
  });

  it('a page of faces: the face size changes and is saved', async () => {
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await userEvent.click((await screen.findAllByTestId('group-card'))[0]!);
    const grid = (await screen.findAllByTestId('face-cell'))[0]!.parentElement!;
    expect(grid.style.getPropertyValue('--face-page')).toBe('80px');
    fireEvent.wheel(grid, { ctrlKey: true, deltaY: -200 });
    expect(grid.style.getPropertyValue('--face-page')).toBe('112px');
    expect(loadPrefs().pageFace).toBe(112);
    expect(loadPrefs().listFace).toBe(48);
  });

  it('the sizes are read back from the preferences after a restart', async () => {
    localStorage.setItem('mm.prefs.v1', JSON.stringify({ listFace: 100, pageFace: 9999 }));
    vi.resetModules();
    const { useFaceSize: fresh } = await import('../state/faceSize');
    expect(fresh.getState().list).toBe(100);
    expect(fresh.getState().page).toBe(256);
  });

  it('is listed in the shortcuts', () => {
    expect(GROUPS.flatMap((g) => g.rows).some(([, what]) => what === 'keyFaceSize')).toBe(true);
  });
});
