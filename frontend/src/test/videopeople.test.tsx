import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { AssetDetail, AssetSummary, Person } from '../api/types';

const post = vi.hoisted(() => vi.fn());
const put = vi.hoisted(() => vi.fn());
const get = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { POST: post, PUT: put, GET: get },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/images', () => ({ thumbs: { cached: () => undefined, request: vi.fn(() => () => undefined) } }));

import { InfoPanel } from '../components/InfoPanel';
import { Thumb } from '../components/Thumb';
import { isGuess } from '../lib/video';
import { personCountParts, personCountsText } from '../lib/personCounts';
import { useUndo } from '../state/undo';

const ok = (data: unknown) => Promise.resolve({ data, response: { ok: true } });
const vp = (id: number, name: string, status: 'probable' | 'confirmed') => ({ person_id: id, person_name: name, status, source: status === 'probable' ? 'same_folder_photos' : 'human', photo_count: 2, evidence_asset_ids: [], decided_by: null, decided_at: null });

const detail = (over: Partial<AssetDetail> = {}) =>
  ({
    id: 9,
    asset_type: 'video',
    revision: 3,
    files: [],
    descriptions: [],
    faces: [],
    tags: [],
    camera: {},
    location: null,
    width: 10,
    height: 10,
    byte_size: 1,
    mime_type: 'video/mp4',
    taken_at: null,
    taken_precision: null,
    taken_source: null,
    read_error: null,
    video_people: [vp(1, 'Maya', 'probable'), vp(2, 'Leon', 'probable'), vp(3, 'Noa', 'confirmed')],
    ...over,
  }) as unknown as AssetDetail;

const summary = (over: Partial<AssetSummary> = {}): AssetSummary =>
  ({ id: 9, asset_type: 'video', duration_ms: 1000, playback: 'ready', width: 10, height: 10, taken_at: null, taken_precision: null, edit_version: 0, previews_ready: true, read_error: null, is_favourite: false, rating: null, probable_person_ids: [], ...over }) as AssetSummary;

beforeEach(() => {
  post.mockReset();
  put.mockReset();
  get.mockReset();
  get.mockImplementation(() => ok({ items: [] }));
  useUndo.setState({ enabled: false, undoStack: [], redoStack: [] });
});

describe('guess mark on a video tile', () => {
  it('isGuess: only a video with a listed person among its probable people', () => {
    expect(isGuess(summary({ probable_person_ids: [4] }), [4, 5])).toBe(true);
    expect(isGuess(summary({ probable_person_ids: [4] }), [5])).toBe(false);
    expect(isGuess(summary({ probable_person_ids: [4] }), [])).toBe(false);
    expect(isGuess(summary({ asset_type: 'image', probable_person_ids: [4] }), [4])).toBe(false);
  });
  it('shows a mark apart from the play button only when asked', () => {
    const { rerender } = render(<Thumb asset={summary()} />);
    expect(screen.queryByTestId('guess-mark')).toBeNull();
    expect(screen.getByTestId('video-play-button')).toBeInTheDocument();
    rerender(<Thumb asset={summary()} guess />);
    const mark = screen.getByTestId('guess-mark');
    expect(mark).toHaveAccessibleName('Probably in this video');
    expect(mark.textContent).toBe('?');
    expect(screen.getByTestId('video-play-button')).not.toBe(mark);
  });
});

describe('people of a video in the info panel', () => {
  it('lists probable and confirmed people; Yes confirms one person and puts the change on the undo stack', async () => {
    post.mockImplementation((path: string) => (path === '/assets/bulk-video-people' ? ok({ matched: 1, changed: 1, skipped: 0, change_id: 41 }) : ok({ matched: 1, changed: 1, skipped: 0 })));
    const changed = vi.fn();
    render(<InfoPanel asset={detail()} onChanged={changed} tagInput={{ current: null }} />);
    expect(screen.getByTestId('info-probably')).toHaveTextContent('Probably');
    expect(screen.getAllByTestId('info-probable-person').map((x) => x.textContent?.replace(/[✓×]/g, ''))).toEqual(['Maya', 'Leon']);
    expect(screen.getAllByTestId('info-confirmed-person')).toHaveLength(1);
    await userEvent.click(screen.getByRole('button', { name: 'Yes, Maya is in this video' }));
    await waitFor(() => expect(changed).toHaveBeenCalledTimes(1));
    expect(post).toHaveBeenCalledWith('/assets/bulk-video-people', { body: { asset_ids: [9], person_ids: [1], action: 'confirm' } });
    expect(useUndo.getState().undoStack).toHaveLength(1);
    expect(useUndo.getState().enabled).toBe(true);

    await useUndo.getState().undo();
    expect(post).toHaveBeenLastCalledWith('/changes/{id}/undo', { params: { path: { id: 41 } } });
  });

  it('No removes a guess; the x of a confirmed person removes that person', async () => {
    post.mockImplementation(() => ok({ matched: 1, changed: 1, skipped: 0, change_id: 7 }));
    render(<InfoPanel asset={detail()} onChanged={() => undefined} tagInput={{ current: null }} />);
    await userEvent.click(screen.getByRole('button', { name: 'No, Leon is not in this video' }));
    await waitFor(() => expect(post).toHaveBeenCalledWith('/assets/bulk-video-people', { body: { asset_ids: [9], person_ids: [2], action: 'remove' } }));
    await userEvent.click(screen.getByRole('button', { name: 'Remove Noa from this video' }));
    await waitFor(() => expect(post).toHaveBeenCalledWith('/assets/bulk-video-people', { body: { asset_ids: [9], person_ids: [3], action: 'remove' } }));
  });

  it('redo sends the request again and the next undo uses the new change_id', async () => {
    let n = 50;
    post.mockImplementation((path: string) => (path === '/assets/bulk-video-people' ? ok({ matched: 1, changed: 1, skipped: 0, change_id: n++ }) : ok({})));
    render(<InfoPanel asset={detail()} onChanged={() => undefined} tagInput={{ current: null }} />);
    await userEvent.click(screen.getByRole('button', { name: 'Yes, Maya is in this video' }));
    await waitFor(() => expect(useUndo.getState().undoStack).toHaveLength(1));
    await useUndo.getState().undo();
    await useUndo.getState().redo();
    await useUndo.getState().undo();
    expect(post).toHaveBeenLastCalledWith('/changes/{id}/undo', { params: { path: { id: 51 } } });
  });

  it('adds a person by hand through the person picker with confirm', async () => {
    const people: Person[] = [{ id: 8, name: 'Dana', cover_face_id: null, confirmed_count: 1, suggested_count: 0, photo_count: 1, video_count: 0, probable_video_count: 0, revision: 1 } as Person];
    get.mockImplementation(() => ok({ items: people }));
    post.mockImplementation(() => ok({ matched: 1, changed: 1, skipped: 0, change_id: 3 }));
    render(<InfoPanel asset={detail({ video_people: [] })} onChanged={() => undefined} tagInput={{ current: null }} />);
    expect(screen.queryByTestId('info-probably')).toBeNull();
    await userEvent.click(screen.getByTestId('video-person-add'));
    await userEvent.click(await screen.findByText('Dana'));
    await waitFor(() => expect(post).toHaveBeenCalledWith('/assets/bulk-video-people', { body: { asset_ids: [9], person_ids: [8], action: 'confirm' } }));
  });

  it('does not show the section for a photo', () => {
    render(<InfoPanel asset={detail({ asset_type: 'image', video_people: [] })} onChanged={() => undefined} tagInput={{ current: null }} />);
    expect(screen.queryByTestId('info-video-people')).toBeNull();
  });
});

describe('place from nearby photos', () => {
  const placed = () => detail({ location: { lat: 1.5, lon: 2.5, place: null, source: 'same_folder_photos', is_approximate: true } as AssetDetail['location'] });
  it('is labelled; Not this place rejects it for this asset and goes on the undo stack', async () => {
    let n = 60;
    post.mockImplementation((path: string) => (path === '/assets/bulk-location' ? ok({ matched: 1, changed: 1, skipped: 0, change_id: n++ }) : ok({})));
    const changed = vi.fn();
    render(<InfoPanel asset={placed()} onChanged={changed} tagInput={{ current: null }} />);
    expect(screen.getByText(/Place from nearby photos, approximate/)).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('reject-nearby-place'));
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(post).toHaveBeenCalledWith('/assets/bulk-location', { body: { selection: { asset_ids: [9] }, location: { type: 'unknown' } } });
    expect(put).not.toHaveBeenCalled();
    expect(useUndo.getState().undoStack).toHaveLength(1);
    await useUndo.getState().undo();
    expect(post).toHaveBeenLastCalledWith('/changes/{id}/undo', { params: { path: { id: 60 } } });
    await useUndo.getState().redo();
    await useUndo.getState().undo();
    expect(post).toHaveBeenLastCalledWith('/changes/{id}/undo', { params: { path: { id: 61 } } });
  });
  it('pushes nothing when the server changed nothing', async () => {
    post.mockImplementation(() => ok({ matched: 1, changed: 0, skipped: 1 }));
    const changed = vi.fn();
    render(<InfoPanel asset={placed()} onChanged={changed} tagInput={{ current: null }} />);
    await userEvent.click(screen.getByTestId('reject-nearby-place'));
    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(useUndo.getState().undoStack).toHaveLength(0);
  });
  it('another source has no reject button', () => {
    render(<InfoPanel asset={detail({ location: { lat: 1, lon: 2, place: null, source: 'video_gps', is_approximate: false } as AssetDetail['location'] })} onChanged={() => undefined} tagInput={{ current: null }} />);
    expect(screen.queryByTestId('reject-nearby-place')).toBeNull();
  });
});

describe('people list counts', () => {
  it('photos, and videos and probable videos when present', () => {
    expect(personCountsText({ photo_count: 120, video_count: 8, probable_video_count: 5 })).toBe('120 photos, 8 videos, 5 probable videos');
    expect(personCountsText({ photo_count: 3, video_count: 0, probable_video_count: 0 })).toBe('3 photos');
    expect(personCountParts({ photo_count: 1, video_count: 1, probable_video_count: 1 })).toEqual({ photos: '1 photo', videos: '1 video', probable: '1 probable video' });
  });
});
