import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: post },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/people', async (orig) => ({ ...(await orig<object>()), useFaceImage: () => ({ url: null, failed: false }) }));

import { PeoplePanel } from '../components/PeoplePanel';
import { DEFAULT_FILTER } from '../lib/filter';
import { useBrowse } from '../state/browse';
import { useContextMenu } from '../state/contextMenu';
import { useFaceFocus, useReveal } from '../state/listNav';
import { useSelection } from '../state/selection';

const face = (id: number, asset_id: number, extra: object = {}) => ({
  id,
  asset_id,
  box: { x: 0, y: 0, w: 1, h: 1 },
  person_id: 1,
  person_name: 'Sam',
  person_status: 'confirmed',
  match_score: 1,
  cluster_id: null,
  video_ms: null,
  video_track: null,
  decided_by: 1,
  revision: 1,
  ...extra,
});
const FACES = [face(11, 101), face(12, 102), face(13, 102), face(14, 104)];
const person = (photo_count: number) => ({ id: 1, name: 'Sam', cover_face_id: null, confirmed_count: 4, suggested_count: 0, photo_count, revision: 1 });
let photos = 4;
let groupPhotos = 6;

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  photos = 4;
  groupPhotos = 6;
  get.mockImplementation((path: string, opts?: { params?: { query?: { status?: string; person_id?: number } } }) => {
    const ok = (data: unknown) => Promise.resolve({ data, response: { ok: true } });
    if (path === '/people') return ok({ items: [person(photos)] });
    if (path === '/people/{id}') return ok(person(photos));
    if (path === '/faces') return ok({ items: opts?.params?.query?.status === 'suggested' ? (opts.params.query.person_id ? [] : [face(21, 201, { person_status: 'suggested' })]) : FACES, next_cursor: null });
    if (path === '/face-clusters') return ok({ items: [{ id: 7, face_count: 4, photo_count: groupPhotos, sample_face_ids: [] }], next_cursor: null });
    return ok({ items: [], next_cursor: null });
  });
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
  useReveal.setState({ request: null });
  useFaceFocus.setState({ chosen: null, asset: null });
  useSelection.setState({ ids: new Set(), cursor: 0, anchor: null });
  useContextMenu.getState().close();
});
afterEach(() => {
  vi.useRealTimers();
});

async function openPerson() {
  render(<PeoplePanel />);
  await userEvent.click(await screen.findByTestId('person-row'));
  await screen.findByTestId('person-detail');
  return screen.findAllByTestId('face-pick');
}

describe('count on the button', () => {
  it('shows the number of photos on the person button, the row menu and disables them at 0', async () => {
    render(<PeoplePanel />);
    const row = await screen.findByTestId('person-row');
    row.focus();
    await userEvent.keyboard('{ContextMenu}');
    expect(useContextMenu.getState().items[0]).toMatchObject({ label: 'Show photos (4)', disabled: false });
    useContextMenu.getState().close();
    await userEvent.click(row);
    expect(await screen.findByTestId('person-show')).toHaveTextContent('Show photos (4)');
    expect(screen.getByTestId('person-show')).toBeEnabled();
  });

  it('is disabled at 0, for a person and for a group', async () => {
    photos = 0;
    groupPhotos = 0;
    render(<PeoplePanel />);
    const row = await screen.findByTestId('person-row');
    row.focus();
    await userEvent.keyboard('{ContextMenu}');
    expect(useContextMenu.getState().items[0]).toMatchObject({ label: 'Show photos (0)', disabled: true });
    useContextMenu.getState().close();
    await userEvent.click(row);
    expect(await screen.findByTestId('person-show')).toBeDisabled();
    await userEvent.click(screen.getByRole('button', { name: /Back to the list/ }));
    await userEvent.click(screen.getByTestId('people-view-groups'));
    const card = await screen.findByTestId('group-card');
    card.focus();
    await userEvent.keyboard('{ContextMenu}');
    expect(useContextMenu.getState().items[0]).toMatchObject({ label: 'Show photos (0)', disabled: true });
    useContextMenu.getState().close();
    await userEvent.click(card);
    expect(await screen.findByTestId('group-show')).toBeDisabled();
  });

  it('shows the group count on the group button', async () => {
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await userEvent.click(await screen.findByTestId('group-card'));
    expect(await screen.findByTestId('group-show')).toHaveTextContent('Show photos (6)');
  });
});

describe('a face leads to its photo', () => {
  it('has named buttons, one tab stop, and the existing buttons stay as they were', async () => {
    const picks = await openPerson();
    expect(picks).toHaveLength(4);
    expect(picks[0]).toHaveAccessibleName('Show the photo of face 1');
    expect(picks.filter((p) => p.tabIndex === 0)).toHaveLength(1);
    expect(screen.getAllByTestId('face-clear')).toHaveLength(4);
    expect(screen.getByRole('list', { name: /Arrow keys choose a face/ })).toBeInTheDocument();
  });

  it('a click asks the main window to show the photo of that person, and the face stays marked', async () => {
    const picks = await openPerson();
    await userEvent.click(picks[1]!);
    expect(useReveal.getState().request).toMatchObject({ assetId: 102, scope: { person: 1 }, open: false });
    expect(screen.getAllByTestId('face-pick')[1]).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getAllByTestId('face-pick')[0]).toHaveAttribute('aria-pressed', 'false');
    // Pressing the button under a face does not move the mark.
    useReveal.setState({ request: null });
    await userEvent.click(screen.getAllByTestId('face-clear')[3]!);
    expect(screen.getAllByTestId('face-pick')[1]).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getAllByTestId('face-pick')[1]!.tabIndex).toBe(0);
  });

  it('a double click and Enter open the photo in the viewer', async () => {
    const picks = await openPerson();
    await userEvent.dblClick(picks[0]!);
    expect(useReveal.getState().request).toMatchObject({ assetId: 101, open: true });
    useReveal.setState({ request: null });
    picks[2]!.focus();
    fireEvent.keyDown(picks[2]!, { key: 'Enter' });
    expect(useReveal.getState().request).toMatchObject({ assetId: 102, open: true });
  });

  it('arrow keys move between faces, and the main window follows after a short wait, only for the last one', async () => {
    const picks = await openPerson();
    vi.useFakeTimers();
    picks[0]!.focus();
    fireEvent.keyDown(picks[0]!, { key: 'ArrowRight' });
    expect(useFaceFocus.getState().chosen).toBe(12);
    // The focus moves with the choice, so the next arrow comes from the next face.
    fireEvent.keyDown(picks[1]!, { key: 'ArrowRight' });
    fireEvent.keyDown(picks[2]!, { key: 'ArrowRight' });
    expect(useFaceFocus.getState().chosen).toBe(14);
    expect(useReveal.getState().request).toBeNull();
    act(() => void vi.advanceTimersByTime(100));
    expect(useReveal.getState().request).toBeNull();
    act(() => void vi.advanceTimersByTime(200));
    expect(useReveal.getState().request).toMatchObject({ assetId: 104, scope: { person: 1 }, open: false });
  });

  it('Home and End go to the first and last face', async () => {
    const picks = await openPerson();
    vi.useFakeTimers();
    fireEvent.keyDown(picks[1]!, { key: 'End' });
    act(() => void vi.advanceTimersByTime(300));
    expect(useReveal.getState().request).toMatchObject({ assetId: 104 });
    fireEvent.keyDown(picks[1]!, { key: 'Home' });
    act(() => void vi.advanceTimersByTime(300));
    expect(useReveal.getState().request).toMatchObject({ assetId: 101 });
  });

  it('mirrors the arrows in right-to-left text', async () => {
    const picks = await openPerson();
    document.documentElement.dir = 'rtl';
    vi.useFakeTimers();
    try {
      fireEvent.keyDown(picks[1]!, { key: 'ArrowLeft' });
      act(() => void vi.advanceTimersByTime(300));
      expect(useFaceFocus.getState().chosen).toBe(13);
    } finally {
      document.documentElement.dir = '';
    }
  });

  it('marks the face of the photo selected in the main window, without asking for anything', async () => {
    await openPerson();
    act(() => useSelection.setState({ ids: new Set([104]) }));
    await waitFor(() => expect(useFaceFocus.getState().chosen).toBe(14));
    expect(screen.getAllByTestId('face-pick')[3]).toHaveAttribute('aria-pressed', 'true');
    expect(useReveal.getState().request).toBeNull();
    // A photo with two faces keeps the face already chosen in it.
    useFaceFocus.getState().choose(13, 102);
    act(() => useSelection.setState({ ids: new Set([102]) }));
    expect(useFaceFocus.getState().chosen).toBe(13);
    // Several selected photos change nothing.
    act(() => useSelection.setState({ ids: new Set([101, 104]) }));
    expect(useFaceFocus.getState().chosen).toBe(13);
  });

  it('uses the group of an opened group, and all photos for suggestions', async () => {
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await userEvent.click(await screen.findByTestId('group-card'));
    await userEvent.click((await screen.findAllByTestId('face-pick'))[0]!);
    expect(useReveal.getState().request).toMatchObject({ assetId: 101, scope: { group: 7 } });
    // Marking a group's face does not change the group's buttons.
    expect(screen.getAllByTestId('face-leave')[0]).toHaveAttribute('aria-pressed', 'false');
    await userEvent.click(screen.getByRole('button', { name: /Back to the list/ }));
    expect(useFaceFocus.getState().chosen).toBeNull();
    await userEvent.click(screen.getByTestId('people-view-suggestions'));
    await userEvent.click((await screen.findAllByTestId('face-pick'))[0]!);
    expect(useReveal.getState().request).toMatchObject({ assetId: 201, scope: { all: true } });
  });

  it('forgets the chosen face when the list is left', async () => {
    const picks = await openPerson();
    await userEvent.click(picks[0]!);
    expect(useFaceFocus.getState().chosen).toBe(11);
    await userEvent.click(screen.getByRole('button', { name: /Back to the list/ }));
    expect(useFaceFocus.getState().chosen).toBeNull();
  });
});
