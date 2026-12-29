import { render, screen, waitFor, within } from '@testing-library/react';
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
import { InfoPanel } from '../components/InfoPanel';
import { PeoplePanel } from '../components/PeoplePanel';
import { DEFAULT_FILTER } from '../lib/filter';
import { plain } from '../lib/peopleText';
import { pickOfUnknown, pickUnknownRange } from '../lib/unknownBulk';
import { useBrowse } from '../state/browse';
import { handleEvent } from '../state/events';
import { endDecision } from '../state/faceGroups';
import { useFaceFocus, useReveal } from '../state/listNav';
import { useNav } from '../state/nav';
import { useToasts } from '../state/toast';

const ok = (data: unknown) => Promise.resolve({ data, response: { ok: true } });
const face = (id: number, status: Face['person_status'] = 'ignored'): Face =>
  ({ id, asset_id: id + 1000, box: { x: 0, y: 0, w: 1, h: 1 }, person_id: null, person_name: null, person_status: status, match_score: null, cluster_id: null, video_ms: null, video_track: null, decided_by: 1, revision: id + 10 }) as Face;

let faces: Face[];
const PAGE = 60;
const bodies = () => post.mock.calls.filter((c) => c[0] === '/faces/decisions').map((c) => (c[1] as { body: { decisions: { face_id: number; revision: number; action: string; person_id?: number }[] } }).body.decisions);

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  localStorage.clear();
  useToasts.setState({ toasts: [] });
  useReveal.setState({ request: null });
  useFaceFocus.setState({ chosen: null, asset: null });
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
  endDecision();
  faces = Array.from({ length: 5 }, (_, i) => face(i + 1));
  get.mockImplementation((path: string, o?: { params?: { query?: { cursor?: string; limit?: number; status?: string } } }) => {
    if (path === '/faces') {
      // Only the faces marked as unknown people answer to status=ignored.
      const status = o?.params?.query?.status;
      const all = faces.filter((f) => f.person_status === status);
      const from = Number(o?.params?.query?.cursor?.split(':')[1] ?? 0);
      const size = o?.params?.query?.limit ?? PAGE;
      return ok({ items: all.slice(from, from + size), next_cursor: from + size < all.length ? `c:${from + size}` : null });
    }
    if (path === '/people') return ok({ items: [{ id: 5, name: 'אורי', revision: 1, photo_count: 1, confirmed_count: 1, suggested_count: 0, cover_face_id: null }], next_cursor: null });
    return ok({ items: [], next_cursor: null });
  });
  post.mockImplementation((_p: string, o: { body: { decisions: { face_id: number; action: string }[] } }) => {
    const results = o.body.decisions.map((d) => ({ face_id: d.face_id, result: 'applied' }));
    const gone = new Set(results.map((r) => r.face_id));
    faces = faces.filter((f) => !gone.has(f.id));
    return ok({ results });
  });
});

async function openUnknown() {
  render(<PeoplePanel />);
  await userEvent.click(await screen.findByTestId('unknown-open'));
  await screen.findAllByTestId('face-cell');
}
async function startSelecting() {
  await openUnknown();
  await userEvent.click(screen.getByTestId('unk-select'));
}
const tick = (id: number) => document.querySelector<HTMLInputElement>(`input[data-testid="face-tick"][data-face-id="${id}"]`)!;
const count = () => screen.getByTestId('unk-count').textContent;

describe('the Unknown people list', () => {
  it('is an entry set apart at the end of the people list, and opens only status=ignored faces', async () => {
    faces = [face(1), face(2, 'not_a_face'), face(3), face(4, 'none')];
    render(<PeoplePanel />);
    const entry = await screen.findByTestId('unknown-open');
    expect(entry.textContent).toContain('Unknown people');
    expect(entry.getAttribute('data-testid')).not.toBe('person-row');
    await userEvent.click(entry);
    const cells = await screen.findAllByTestId('face-cell');
    expect(cells.map((c) => c.getAttribute('data-face-id'))).toEqual(['1', '3']);
    const faceCalls = get.mock.calls.filter((c) => c[0] === '/faces');
    expect(faceCalls.every((c) => (c[1] as { params: { query: { status: string } } }).params.query.status === 'ignored')).toBe(true);
  });

  it('says so when nobody is marked, and goes back to the people', async () => {
    faces = [];
    render(<PeoplePanel />);
    await userEvent.click(await screen.findByTestId('unknown-open'));
    expect(await screen.findByTestId('unknown-none')).toBeInTheDocument();
    await userEvent.click(screen.getByTestId('unknown-back'));
    expect(await screen.findByTestId('people-list')).toBeInTheDocument();
  });

  it('pages like the other face lists', async () => {
    faces = Array.from({ length: 70 }, (_, i) => face(i + 1));
    await openUnknown();
    expect(screen.getAllByTestId('face-cell')).toHaveLength(PAGE);
    await userEvent.click(screen.getByRole('button', { name: 'Loading more photos…' }));
    await waitFor(() => expect(screen.getAllByTestId('face-cell')).toHaveLength(70));
  });

  it('a chosen face shows its photo in the main window (Enter opens it)', async () => {
    await openUnknown();
    const picks = screen.getAllByTestId('face-pick');
    await userEvent.click(picks[2]!);
    expect(useReveal.getState().request).toMatchObject({ assetId: 1003, scope: { all: true }, open: false });
    picks[2]!.focus();
    await userEvent.keyboard('{Enter}');
    expect(useReveal.getState().request).toMatchObject({ assetId: 1003, open: true });
  });

  it('reads the list again on a person event', async () => {
    await openUnknown();
    const before = get.mock.calls.filter((c) => c[0] === '/faces').length;
    faces = [...faces, face(9)];
    handleEvent({ type: 'person.changed' } as never);
    await waitFor(() => expect(screen.getAllByTestId('face-cell')).toHaveLength(6));
    expect(get.mock.calls.filter((c) => c[0] === '/faces').length).toBeGreaterThan(before);
  });

  it('keeps the loaded pages after a Bring back and after a live event', async () => {
    faces = Array.from({ length: 130 }, (_, i) => face(i + 1));
    await openUnknown();
    await userEvent.click(screen.getByRole('button', { name: 'Loading more photos…' }));
    await waitFor(() => expect(screen.getAllByTestId('face-cell')).toHaveLength(120));
    await userEvent.click(screen.getAllByTestId('unknown-face-back')[5]!);
    await waitFor(() => expect(screen.getAllByTestId('face-cell').length).toBe(119));
    expect(document.querySelector('[data-face-id="6"]')).toBeNull();
    handleEvent({ type: 'person.changed' } as never);
    await waitFor(() => expect(get.mock.calls.filter((c) => c[0] === '/faces').length).toBeGreaterThan(3));
    expect(screen.getAllByTestId('face-cell').length).toBeGreaterThanOrEqual(119);
    expect(useToasts.getState().toasts.map((x) => x.text).join(' ')).toMatch(/may get a suggested name again/);
  });

  it('a slow re-read that started before a decision does not bring the decided face back', async () => {
    await openUnknown();
    const stale = faces.map((f) => f);
    let release: (v: unknown) => void = () => undefined;
    const base = get.getMockImplementation()!;
    let held = false;
    get.mockImplementation((path: string, o?: unknown) => {
      if (path === '/faces' && !held) {
        held = true;
        return new Promise((r) => (release = r));
      }
      return base(path, o);
    });
    handleEvent({ type: 'person.changed' } as never);
    await waitFor(() => expect(held).toBe(true));
    await userEvent.click(screen.getAllByTestId('unknown-face-back')[1]!);
    await waitFor(() => expect(document.querySelector('[data-face-id="2"]')).toBeNull());
    release({ data: { items: stale, next_cursor: null }, response: { ok: true } });
    await new Promise((r) => setTimeout(r, 50));
    expect(document.querySelector('[data-face-id="2"]')).toBeNull();
    expect(screen.getAllByTestId('face-cell')).toHaveLength(4);
  });

  it('bulk Name and bulk Bring back take the decided faces out of the list at once', async () => {
    await startSelecting();
    await userEvent.click(tick(1));
    await userEvent.click(tick(2));
    // The re-read after the run is held back: the faces must already be gone.
    const base = get.getMockImplementation()!;
    get.mockImplementation((path: string, o?: unknown) => (path === '/faces' ? new Promise(() => undefined) : base(path, o)));
    await userEvent.click(screen.getByTestId('unk-back'));
    await userEvent.click(screen.getByTestId('unk-confirm-go'));
    await waitFor(() => expect(screen.getAllByTestId('face-cell').map((c) => c.getAttribute('data-face-id'))).toEqual(['3', '4', '5']));
  });

  it('the entry is the first thing in the people list, before the people', async () => {
    render(<PeoplePanel />);
    const list = await screen.findByTestId('people-list');
    expect(list.firstElementChild?.getAttribute('data-testid')).toBe('unknown-open');
  });

  it('one face: Bring back sends clear with the seen revision', async () => {
    await openUnknown();
    await userEvent.click(screen.getAllByTestId('unknown-face-back')[1]!);
    await waitFor(() => expect(bodies()).toEqual([[{ face_id: 2, revision: 12, action: 'clear' }]]));
  });
});

describe('selecting several unknown faces', () => {
  it('ticks, Shift range, Select all, Clear and Esc', async () => {
    faces = Array.from({ length: 130 }, (_, i) => face(i + 1));
    await openUnknown();
    expect(screen.queryAllByTestId('face-tick')).toHaveLength(0);
    await userEvent.click(screen.getByTestId('unk-select'));
    const user = userEvent.setup();
    await user.click(tick(2));
    await user.keyboard('{Shift>}');
    await user.click(tick(5));
    await user.keyboard('{/Shift}');
    expect(count()).toBe('4 selected');
    await user.click(screen.getByTestId('unk-all'));
    await waitFor(() => expect(count()).toBe('130 selected'));
    await user.click(screen.getByTestId('unk-clear'));
    expect(count()).toBe('0 selected');
    await user.click(tick(1));
    await user.keyboard('{Escape}');
    expect(screen.queryByTestId('unk-bar')).toBeNull();
    expect(bodies()).toEqual([]);
  });

  it('Esc with the viewer open leaves the selection alone', async () => {
    await startSelecting();
    await userEvent.click(tick(1));
    useNav.setState({ viewerId: 1001 });
    await userEvent.keyboard('{Escape}');
    expect(count()).toBe('1 selected');
    useNav.setState({ viewerId: null });
  });

  it('Bring back: a summary first, nothing sent before Confirm, then one clear per face with its revision', async () => {
    await startSelecting();
    for (const id of [1, 3, 4]) await userEvent.click(tick(id));
    await userEvent.click(screen.getByTestId('unk-back'));
    expect(screen.getByTestId('unk-confirm-total').textContent).toBe('Total: 3 faces');
    expect(post).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('unk-confirm-cancel'));
    expect(post).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('unk-back'));
    await userEvent.click(screen.getByTestId('unk-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('unk-message').textContent).toBe('Brought back 3 faces. They are back among unnamed faces and may get a suggested name again.'));
    expect(bodies()).toEqual([
      [
        { face_id: 1, revision: 11, action: 'clear' },
        { face_id: 3, revision: 13, action: 'clear' },
        { face_id: 4, revision: 14, action: 'clear' },
      ],
    ]);
    expect(screen.getAllByTestId('face-cell').map((c) => c.getAttribute('data-face-id'))).toEqual(['2', '5']);
    expect(count()).toBe('0 selected');
  });

  it('Name: the person picker, a summary with the Hebrew name isolated, then confirm with that person', async () => {
    await startSelecting();
    await userEvent.click(tick(2));
    await userEvent.click(tick(5));
    await userEvent.click(screen.getByTestId('unk-name'));
    await userEvent.click(await screen.findByText('אורי'));
    const dialog = await screen.findByTestId('unk-confirm-total');
    expect(dialog.textContent).toBe('Total: 2 faces');
    expect(plain(screen.getByTestId('unk-confirm-note').textContent ?? '')).toContain('named as אורי');
    expect(post).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('unk-confirm-go'));
    await waitFor(() => expect(plain(screen.getByTestId('unk-message').textContent ?? '')).toBe('Named 2 faces as אורי.'));
    expect(bodies()).toEqual([
      [
        { face_id: 2, revision: 12, action: 'confirm', person_id: 5 },
        { face_id: 5, revision: 15, action: 'confirm', person_id: 5 },
      ],
    ]);
  });

  it('a face that changed meanwhile is reported, not hidden', async () => {
    post.mockImplementation((_p: string, o: { body: { decisions: { face_id: number }[] } }) => ok({ results: o.body.decisions.map((d) => ({ face_id: d.face_id, result: d.face_id === 1 ? 'revision_conflict' : 'applied' })) }));
    await startSelecting();
    await userEvent.click(tick(1));
    await userEvent.click(tick(2));
    await userEvent.click(screen.getByTestId('unk-back'));
    await userEvent.click(screen.getByTestId('unk-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('unk-message').textContent).toBe('Brought back 1 face. They are back among unnamed faces and may get a suggested name again. 1 face changed meanwhile and were skipped.'));
  });
});

describe('helpers', () => {
  it('only an ignored face can be picked, never one marked not a face', () => {
    expect(pickOfUnknown(face(1))).toEqual({ faceId: 1, revision: 11 });
    expect(pickOfUnknown(face(2, 'not_a_face'))).toBeNull();
    expect(pickOfUnknown(face(3, 'none'))).toBeNull();
    expect(pickUnknownRange([face(1), face(2), face(3), face(4)], 4, 2).map((p) => p.faceId)).toEqual([2, 3, 4]);
  });
});

describe('Groups: Select several, Unknown people', () => {
  const group = (id: number, faces = 4) => ({ id, face_count: faces, photo_count: 3, sample_face_ids: [], suggestion: { person_id: 5, person_name: 'Dana', score: 0.9 } });
  let list: ReturnType<typeof group>[];
  const sent = () => post.mock.calls.filter((c) => String(c[0]).includes('/face-clusters/')).map((c) => ({ id: (c[1] as { params: { path: { id: number } } }).params.path.id, body: (c[1] as { body: Record<string, unknown> }).body }));
  beforeEach(() => {
    list = [group(1), group(2, 3), group(3)];
    const base = get.getMockImplementation()!;
    get.mockImplementation((path: string, o?: unknown) => (path === '/face-clusters' ? ok({ items: list, next_cursor: null }) : base(path, o)));
    post.mockImplementation((_p: string, o: { params: { path: { id: number } } }) => {
      list = list.filter((g) => g.id !== o.params.path.id);
      return ok({ matched: 4, changed: 4, skipped: 0 });
    });
  });
  async function select(ids: number[]) {
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await screen.findAllByTestId('group-card');
    await userEvent.click(screen.getByTestId('groups-select'));
    for (const id of ids) await userEvent.click(document.querySelector<HTMLInputElement>(`input[data-testid="group-pick"][data-cluster-id="${id}"]`)!);
  }

  it('shows the count, a summary first, saves nothing before Confirm, then sends ignore per group', async () => {
    await select([1, 2]);
    const button = screen.getByTestId('groups-unknown');
    expect(button.textContent).toBe('Unknown people (2)');
    await userEvent.click(button);
    expect(screen.getByTestId('groups-confirm-total').textContent).toBe('Total: 2 groups, 7 faces');
    expect(screen.getByTestId('groups-confirm-note').textContent).toContain('bring them back from Unknown people');
    expect(sent()).toEqual([]);
    await userEvent.click(screen.getByTestId('groups-confirm-cancel'));
    expect(sent()).toEqual([]);
    await userEvent.click(screen.getByTestId('groups-unknown'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toBe('Moved 2 groups (8 faces) to Unknown people.'));
    expect(sent()).toEqual([
      { id: 1, body: { action: 'ignore', exclude_face_ids: [] } },
      { id: 2, body: { action: 'ignore', exclude_face_ids: [] } },
    ]);
  });

  it('unnamed groups can be ticked and moved to Unknown people; naming skips them and says how many', async () => {
    list = [group(1), { ...group(2, 3), suggestion: null as never }, { ...group(3, 5), suggestion: null as never }];
    await select([1, 2, 3]);
    expect(screen.getByTestId('groups-unknown').textContent).toBe('Unknown people (3)');
    expect(screen.getByTestId('groups-accept').textContent).toBe('Accept selected (1)');
    expect(screen.getByTestId('groups-reject').textContent).toBe('Not these people (1)');
    await userEvent.click(screen.getByTestId('groups-accept'));
    expect(screen.getByTestId('groups-confirm-total').textContent).toBe('Total: 1 group, 4 faces');
    expect(screen.getByTestId('groups-confirm-skipped').textContent).toBe('2 groups ticked without a suggested name will be skipped.');
    await userEvent.click(screen.getByTestId('groups-confirm-cancel'));
    expect(sent()).toEqual([]);
    await userEvent.click(screen.getByTestId('groups-unknown'));
    expect(screen.getByTestId('groups-confirm-total').textContent).toBe('Total: 3 groups, 12 faces');
    expect(screen.queryByTestId('groups-confirm-skipped')).toBeNull();
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(sent().map((x) => x.id)).toEqual([1, 2, 3]));
    expect(sent().every((x) => x.body['action'] === 'ignore' && x.body['person_id'] === undefined)).toBe(true);
  });

  it('Select all shown ticks every loaded group; Select all suggested keeps its meaning; Clear and Esc work', async () => {
    list = [group(1), { ...group(2), suggestion: null as never }, { ...group(3), suggestion: null as never }];
    await select([]);
    await userEvent.click(screen.getByTestId('groups-select-all'));
    await waitFor(() => expect(screen.getByTestId('groups-selected-count').textContent).toBe('1 selected'));
    await userEvent.click(screen.getByTestId('groups-select-shown'));
    expect(screen.getByTestId('groups-selected-count').textContent).toBe('3 selected');
    await userEvent.click(screen.getByTestId('groups-select-clear'));
    expect(screen.getByTestId('groups-selected-count').textContent).toBe('0 selected');
    await userEvent.click(screen.getByTestId('groups-select-shown'));
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByTestId('groups-select-bar')).toBeNull();
  });

  it('reports the groups that failed and keeps them selected', async () => {
    post.mockImplementation((_p: string, o: { params: { path: { id: number } } }) => {
      if (o.params.path.id === 2) return Promise.reject(Object.assign(new Error('x'), { status: 500, code: 'server_error' }));
      list = list.filter((g) => g.id !== o.params.path.id);
      return ok({ matched: 4, changed: 4, skipped: 0 });
    });
    await select([1, 2]);
    await userEvent.click(screen.getByTestId('groups-unknown'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toContain('Moved 1 group'));
    expect(screen.getByTestId('groups-message').textContent).toContain('Failed: 1 group.');
  });

  it('the group button reads "Unknown" and asks before moving', async () => {
    render(<PeoplePanel />);
    await userEvent.click(screen.getByTestId('people-view-groups'));
    await userEvent.click((await screen.findAllByTestId('group-card'))[0]!);
    const btn = await screen.findByTestId('group-ignore');
    expect(btn.textContent).toBe('Unknown');
    await userEvent.click(btn);
    expect(screen.getByText(/Move these faces to Unknown people\?/)).toBeInTheDocument();
  });
});

describe('one face in the info panel', () => {
  const asset = (f: Face[]) => ({ id: 1, files: [], byte_size: 1, mime_type: 'image/jpeg', width: 1, height: 1, taken_at: null, taken_precision: null, taken_source: null, location: null, camera: {}, tags: [], descriptions: [], faces: f, video: null, read_error: null });
  const renderInfo = (f: Face[]) => render(<InfoPanel asset={asset(f) as never} onChanged={() => undefined} tagInput={{ current: null }} />);

  it('an unnamed or suggested face can be marked Unknown person (ignore); a named one cannot', async () => {
    renderInfo([face(1, 'none'), { ...face(2, 'suggested'), person_id: 5, person_name: 'Dana' }, { ...face(3, 'confirmed'), person_id: 5, person_name: 'Dana' }]);
    const buttons = screen.getAllByTestId('face-unknown');
    expect(buttons).toHaveLength(2);
    await userEvent.click(buttons[0]!);
    await waitFor(() => expect(bodies()).toEqual([[{ face_id: 1, revision: 11, action: 'ignore' }]]));
  });

  it('an ignored face reads Unknown person with Bring back (clear)', async () => {
    renderInfo([face(4)]);
    const row = screen.getByTestId('info-face');
    expect(within(row).getByText('Unknown person')).toBeInTheDocument();
    expect(screen.queryByTestId('face-unknown')).toBeNull();
    await userEvent.click(screen.getByTestId('face-bring-back'));
    await waitFor(() => expect(bodies()).toEqual([[{ face_id: 4, revision: 14, action: 'clear' }]]));
  });

describe('faces from a video', () => {
  it('marks a video face with its moment and leaves photo faces plain', async () => {
    faces = [face(1), { ...face(2), video_ms: 83000, video_track: 1 }];
    await openUnknown();
    const marks = screen.getAllByTestId('face-from-video');
    expect(marks).toHaveLength(1);
    expect(marks[0]).toHaveTextContent('1:23');
  });
});

});
