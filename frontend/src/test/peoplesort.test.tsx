import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: vi.fn() },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/people', async (orig) => ({ ...(await orig<object>()), useFaceImage: () => ({ url: null, failed: false }) }));

import { PeoplePanel } from '../components/PeoplePanel';
import { byAppearances } from '../lib/peopleSort';
import { loadPrefs } from '../platform/prefs';
import { useUi } from '../state/ui';
import userEvent from '@testing-library/user-event';

const person = (id: number, name: string, photo_count: number) => ({ id, name, revision: 1, photo_count, confirmed_count: photo_count, suggested_count: 0, cover_face_id: null });

describe('people sorted by appearances', () => {
  beforeEach(() => {
    get.mockReset();
    localStorage.clear();
    useUi.setState({ peopleSort: 'photos' });
  });
  it('most photos first; ties keep the server (name) order, then id', () => {
    const list = [person(3, 'Avi', 5), person(1, 'Dana', 9), person(2, 'Ben', 5), person(4, 'Eli', 0)];
    expect(byAppearances(list).map((p) => p.id)).toEqual([1, 3, 2, 4]);
    expect(byAppearances([person(8, 'X', 2), person(7, 'X', 2)]).map((p) => p.id)).toEqual([8, 7]);
  });
  it('the list shows that order, Unknown people first', async () => {
    get.mockImplementation(() => Promise.resolve({ data: { items: [person(3, 'Avi', 5), person(1, 'Dana', 9), person(2, 'Ben', 5)], next_cursor: null } }));
    render(<PeoplePanel />);
    await screen.findAllByTestId('person-row');
    expect(screen.getByTestId('people-list').firstElementChild?.getAttribute('data-testid')).toBe('unknown-open');
    expect(screen.getAllByTestId('person-row').map((r) => r.getAttribute('data-person-id'))).toEqual(['1', '3', '2']);
  });
  it('A–Z shows the server order; the choice is remembered and defaults to most photos', async () => {
    get.mockImplementation(() => Promise.resolve({ data: { items: [person(3, 'Avi', 5), person(1, 'Dana', 9), person(2, 'Ben', 5)], next_cursor: null } }));
    expect(loadPrefs().peopleSort).toBe('photos');
    render(<PeoplePanel />);
    await screen.findAllByTestId('person-row');
    expect(screen.getByTestId('people-sort-photos').getAttribute('aria-pressed')).toBe('true');
    await userEvent.click(screen.getByTestId('people-sort-name'));
    expect(screen.getAllByTestId('person-row').map((r) => r.getAttribute('data-person-id'))).toEqual(['3', '1', '2']);
    expect(loadPrefs().peopleSort).toBe('name');
    await userEvent.click(screen.getByTestId('people-sort-photos'));
    expect(screen.getAllByTestId('person-row').map((r) => r.getAttribute('data-person-id'))).toEqual(['1', '3', '2']);
    expect(loadPrefs().peopleSort).toBe('photos');
  });
});
