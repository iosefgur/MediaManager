import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { AssetDetail, Face } from '../api/types';

const post = vi.hoisted(() => vi.fn());
const get = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { POST: post, PUT: vi.fn(), GET: get },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/images', () => ({ thumbs: { cached: () => undefined, request: vi.fn(() => () => undefined) } }));

import { InfoPanel, groupVideoFaces } from '../components/InfoPanel';
import { formatMoment } from '../lib/video';

const face = (id: number, over: Partial<Face> = {}): Face =>
  ({ id, asset_id: 9, box: null, person_id: null, person_name: null, person_status: 'none', match_score: null, cluster_id: null, video_ms: id * 1000, video_track: 1, decided_by: null, revision: 1, ...over }) as unknown as Face;

const detail = (faces: Face[], type: 'video' | 'image' = 'video'): AssetDetail =>
  ({ id: 9, asset_type: type, revision: 1, files: [], descriptions: [], faces, tags: [], camera: {}, location: null, width: 10, height: 10, byte_size: 1, mime_type: 'video/mp4', taken_at: null, taken_precision: null, taken_source: null, read_error: null, video_people: [] }) as unknown as AssetDetail;

beforeEach(() => {
  post.mockReset();
  get.mockReset();
  get.mockImplementation(() => Promise.resolve({ data: { items: [] } }));
});

describe('faces in a video', () => {
  it('formats the moment in whole seconds, rounded down', () => {
    expect(formatMoment(0)).toBe('0:00');
    expect(formatMoment(41999)).toBe('0:41');
    expect(formatMoment(3723000)).toBe('1:02:03');
  });

  it('groups confirmed faces by person and the others by track, each by time', () => {
    const groups = groupVideoFaces([
      face(5, { video_ms: 50000, person_id: 7, person_status: 'confirmed', person_name: 'Dana', video_track: 1 }),
      face(2, { video_ms: 2000, video_track: 2 }),
      face(3, { video_ms: 1000, person_id: 7, person_status: 'confirmed', person_name: 'Dana', video_track: 3 }),
      face(4, { video_ms: 9000, video_track: 2 }),
    ]);
    expect(groups.map((g) => [g.key, g.faces.map((f) => f.id)])).toEqual([
      ['p7', [3, 5]],
      ['t2', [2, 4]],
    ]);
  });

  it('shows the moment of each face and plays from it', async () => {
    const onPlayFrom = vi.fn();
    render(<InfoPanel asset={detail([face(1, { video_ms: 65000 }), face(2, { video_ms: 5000, video_track: 2 })])} onChanged={() => undefined} tagInput={{ current: null }} onPlayFrom={onPlayFrom} />);
    expect(screen.getAllByTestId('info-face-group')).toHaveLength(2);
    const first = screen.getAllByTestId('info-face')[0]!;
    await userEvent.click(within(first).getByTestId('face-play-from'));
    expect(onPlayFrom).toHaveBeenCalledWith(65000);
    expect(within(first).getByTestId('face-play-from')).toHaveTextContent('1:05');
  });

  it('a photo shows its faces as before, with no moment', () => {
    render(<InfoPanel asset={detail([face(1, { video_ms: null, video_track: null })], 'image')} onChanged={() => undefined} tagInput={{ current: null }} />);
    expect(screen.queryByTestId('face-play-from')).toBeNull();
    expect(screen.queryByTestId('info-face-groups')).toBeNull();
    expect(screen.getAllByTestId('info-face')).toHaveLength(1);
  });
});
