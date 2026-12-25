import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: vi.fn() },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/people', async (orig) => ({ ...(await orig<object>()), useFaceImage: () => ({ url: null, failed: false }) }));

import { PEOPLE_RELOAD_QUIET_MS, PeoplePanel } from '../components/PeoplePanel';
import { handleEvent, useLive } from '../state/events';

const person = (id: number, name: string) => ({ id, name, revision: 1, photo_count: 1, confirmed_count: 1, suggested_count: 0, cover_face_id: null });
const peopleCalls = () => get.mock.calls.filter((c) => c[0] === '/people').length;
const changed = () => handleEvent({ type: 'person.changed', data: { person_id: 1 } } as never);
const advance = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));

let names: string[];
beforeEach(() => {
  vi.useFakeTimers();
  get.mockReset();
  names = ['Old'];
  useLive.setState({ peopleEpoch: 0 });
  get.mockImplementation((path: string) => Promise.resolve({ data: { items: path === '/people' ? names.map((n, i) => person(i + 1, n)) : [], next_cursor: null } }));
});
afterEach(() => vi.useRealTimers());

describe('people list reload', () => {
  it('a burst of 20 person.changed events asks for /people at most twice and ends on the newest list', async () => {
    render(<PeoplePanel />);
    await advance(0);
    expect(screen.getByText('Old')).toBeTruthy();
    const before = peopleCalls();
    names = ['Newest'];
    act(() => {
      for (let i = 0; i < 20; i++) changed();
    });
    await advance(PEOPLE_RELOAD_QUIET_MS + 50);
    expect(peopleCalls() - before).toBeLessThanOrEqual(2);
    expect(screen.getByText('Newest')).toBeTruthy();
    expect(screen.queryByText('Old')).toBeNull();
  });

  it('keeps the old list on screen while a reload runs', async () => {
    render(<PeoplePanel />);
    await advance(0);
    let release: (v: unknown) => void = () => undefined;
    get.mockImplementation((path: string) =>
      path === '/people' ? new Promise((r) => (release = r)) : Promise.resolve({ data: { items: [], next_cursor: null } }),
    );
    act(() => changed());
    await advance(PEOPLE_RELOAD_QUIET_MS + 50);
    expect(screen.getByText('Old')).toBeTruthy();
    expect(screen.queryByTestId('people-loading')).toBeNull();
    await act(async () => release({ data: { items: [person(1, 'Fresh')], next_cursor: null } }));
    expect(screen.getByText('Fresh')).toBeTruthy();
  });

  it('shows the loading text on the first load only', async () => {
    let release: (v: unknown) => void = () => undefined;
    get.mockImplementation((path: string) =>
      path === '/people' ? new Promise((r) => (release = r)) : Promise.resolve({ data: { items: [], next_cursor: null } }),
    );
    render(<PeoplePanel />);
    await advance(0);
    expect(screen.getByTestId('people-loading').textContent).toBe('Loading people…');
    await act(async () => release({ data: { items: [person(1, 'Old')], next_cursor: null } }));
    expect(screen.queryByTestId('people-loading')).toBeNull();
    expect(screen.getByText('Old')).toBeTruthy();
  });
});
