import { act, fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
const renders = vi.hoisted(() => ({ n: 0 }));
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: post },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
// Every row draws one crop; counting its renders counts the row renders.
vi.mock('../components/FaceParts', async (orig) => {
  const real = await orig<typeof import('../components/FaceParts')>();
  const count = () => {
    renders.n += 1;
    return null;
  };
  return { ...real, FaceThumb: count, LazyFaceThumb: count };
});

import { PeoplePanel } from '../components/PeoplePanel';
import { DEFAULT_FILTER } from '../lib/filter';
import { useBrowse } from '../state/browse';

const N = 1300;
const items = Array.from({ length: N }, (_, i) => ({ id: i + 1, face_count: 3, photo_count: 2, sample_face_ids: [i + 1], suggestion: null }));

beforeEach(() => {
  get.mockReset();
  localStorage.clear();
  get.mockImplementation((path: string) =>
    Promise.resolve({ data: path === '/face-clusters' ? { items, next_cursor: null } : { items: [], next_cursor: null }, response: { ok: true } }),
  );
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
});

describe('scrolling the unnamed groups', () => {
  it('draws a row again only when its own data changes', async () => {
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await screen.findAllByTestId('group-card');
    const scroller = screen.getByTestId('groups-view');
    const drawn = screen.getAllByTestId('group-card').length;
    expect(drawn).toBeLessThan(60);
    renders.n = 0;
    // 20 small steps: each moves the window by one row.
    for (let step = 1; step <= 20; step++) {
      await act(async () => {
        scroller.scrollTop = step * 64;
        fireEvent.scroll(scroller);
      });
    }
    // Only rows entering the window are drawn (about one per step); rows already on screen are left alone.
    console.log(`group-scroll: rows on screen ${drawn}, row renders in 20 scroll steps ${renders.n}`);
    expect(renders.n).toBeLessThanOrEqual(20 * 3);
  });
});
