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
import { PeoplePanel } from '../components/PeoplePanel';
import { plain } from '../lib/peopleText';
import { useFaceFocus, useReveal } from '../state/listNav';
import { useNav } from '../state/nav';
import { useToasts } from '../state/toast';

const ok = (data: unknown) => Promise.resolve({ data, response: { ok: true } });
const PEOPLE: Record<number, string> = { 5: 'Dana', 6: 'אורי' };
const face = (id: number, person = 5, score = 0.8): Face =>
  ({ id, asset_id: id + 1000, box: { x: 0, y: 0, w: 1, h: 1 }, person_id: person, person_name: PEOPLE[person], person_status: 'suggested', match_score: score, cluster_id: null, video_ms: null, video_track: null, decided_by: null, revision: 1 }) as Face;

let faces: Face[];
/** What the server answers for a decision; default: applied. */
let outcome: (faceId: number) => string;
const PAGE = 60;
const bodies = () => post.mock.calls.map((c) => (c[1] as { body: { decisions: { face_id: number; revision: number; action: string; person_id: number }[] } }).body.decisions);

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  useToasts.setState({ toasts: [] });
  useReveal.setState({ request: null });
  useFaceFocus.setState({ chosen: null, asset: null });
  faces = Array.from({ length: 5 }, (_, i) => face(i + 1));
  outcome = () => 'applied';
  get.mockImplementation((path: string, o?: { params?: { query?: { cursor?: string; limit?: number } } }) => {
    if (path === '/faces') {
      const from = Number(o?.params?.query?.cursor?.split(':')[1] ?? 0);
      const size = o?.params?.query?.limit ?? PAGE;
      const items = faces.slice(from, from + size);
      return ok({ items, next_cursor: from + size < faces.length ? `c:${from + size}` : null });
    }
    return ok({ items: [], next_cursor: null });
  });
  post.mockImplementation((_p: string, o: { body: { decisions: { face_id: number; action: string }[] } }) => {
    const results = o.body.decisions.map((d) => ({ face_id: d.face_id, result: outcome(d.face_id) }));
    const done = new Set(results.filter((r) => r.result === 'applied').map((r) => r.face_id));
    faces = faces.filter((f) => !done.has(f.id));
    return ok({ results });
  });
});

async function openSuggestions() {
  render(<PeoplePanel />);
  await userEvent.click(screen.getByTestId('people-view-suggestions'));
  await screen.findAllByTestId('face-cell');
}
async function startSelecting() {
  await openSuggestions();
  await userEvent.click(screen.getByTestId('sug-select'));
}
const tick = (id: number) => document.querySelector<HTMLInputElement>(`input[data-testid="face-tick"][data-face-id="${id}"]`)!;
const count = () => screen.getByTestId('sug-count').textContent;

describe('selecting several suggested faces', () => {
  it('shows ticks only while selecting, toggles with click, and counts', async () => {
    await openSuggestions();
    expect(screen.queryAllByTestId('face-tick')).toHaveLength(0);
    await userEvent.click(screen.getByTestId('sug-select'));
    expect(screen.getAllByTestId('face-tick')).toHaveLength(5);
    await userEvent.click(tick(1));
    await userEvent.click(tick(3));
    expect(count()).toBe('2 selected');
    expect(tick(1).checked).toBe(true);
    await userEvent.click(tick(1));
    expect(count()).toBe('1 selected');
    expect(plain(tick(2).getAttribute('aria-label') ?? '')).toBe('Select the face suggested as Dana');
  });
  it('Space toggles the focused tick', async () => {
    await startSelecting();
    tick(2).focus();
    await userEvent.keyboard(' ');
    expect(count()).toBe('1 selected');
  });
  it('Shift+click ticks the range between the last two clicks', async () => {
    faces = Array.from({ length: 8 }, (_, i) => face(i + 1));
    await startSelecting();
    const user = userEvent.setup();
    await user.click(tick(2));
    await user.keyboard('{Shift>}');
    await user.click(tick(5));
    await user.keyboard('{/Shift}');
    expect(count()).toBe('4 selected');
    expect([2, 3, 4, 5].every((id) => tick(id).checked)).toBe(true);
    expect(tick(6).checked).toBe(false);
  });
  it('Select all reads the pages that are not loaded yet; Clear empties', async () => {
    faces = Array.from({ length: 130 }, (_, i) => face(i + 1));
    await startSelecting();
    expect(screen.getAllByTestId('face-tick')).toHaveLength(PAGE);
    await userEvent.click(screen.getByTestId('sug-all'));
    await waitFor(() => expect(count()).toBe('130 selected'));
    await userEvent.click(screen.getByTestId('sug-clear'));
    expect(count()).toBe('0 selected');
  });
  it('Esc leaves selecting and drops the selection', async () => {
    await startSelecting();
    await userEvent.click(tick(1));
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByTestId('sug-bar')).toBeNull();
    await userEvent.click(screen.getByTestId('sug-select'));
    expect(count()).toBe('0 selected');
  });
});

describe('Esc and the Hebrew summary', () => {
  it('Esc with the viewer open leaves the selection alone; without it, it leaves selecting', async () => {
    await startSelecting();
    await userEvent.click(tick(1));
    useNav.setState({ viewerId: 1001 });
    await userEvent.keyboard('{Escape}');
    expect(count()).toBe('1 selected');
    useNav.setState({ viewerId: null });
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByTestId('sug-bar')).toBeNull();
  });
  it('a Hebrew name in the summary keeps the line left to right with the name isolated', async () => {
    faces = [face(1, 6)];
    await startSelecting();
    await userEvent.click(tick(1));
    await userEvent.click(screen.getByTestId('sug-accept'));
    const line = within(screen.getByTestId('sug-confirm-lines')).getByRole('listitem');
    expect(line.getAttribute('dir')).toBe('ltr');
    expect(line.textContent).toBe('\u{2068}אורי\u{2069}: 1 face');
  });
});

describe('the summary and the run', () => {
  it('sends nothing before Confirm; Cancel sends nothing at all', async () => {
    faces = [face(1), face(2, 6), face(3), face(4, 6), face(5, 6)];
    await startSelecting();
    for (const id of [1, 2, 3, 4, 5]) await userEvent.click(tick(id));
    await userEvent.click(screen.getByTestId('sug-accept'));
    const lines = within(screen.getByTestId('sug-confirm-lines')).getAllByRole('listitem').map((l) => plain(l.textContent ?? ''));
    expect(lines).toEqual(['אורי: 3 faces', 'Dana: 2 faces']);
    expect(plain(screen.getByTestId('sug-confirm-total').textContent ?? '')).toBe('Total: 5 faces');
    expect(post).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('sug-confirm-cancel'));
    expect(post).not.toHaveBeenCalled();
    expect(count()).toBe('5 selected');
  });
  it('Accept selected confirms each face as its own suggested person, with the revision seen', async () => {
    faces = [face(1), face(2, 6), face(3)];
    await startSelecting();
    for (const id of [1, 2]) await userEvent.click(tick(id));
    await userEvent.click(screen.getByTestId('sug-accept'));
    await userEvent.click(screen.getByTestId('sug-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('sug-message').textContent).toContain('Confirmed 2 faces.'));
    expect(bodies()).toEqual([
      [
        { face_id: 1, revision: 1, action: 'confirm', person_id: 5 },
        { face_id: 2, revision: 1, action: 'confirm', person_id: 6 },
      ],
    ]);
    await waitFor(() => expect(screen.getAllByTestId('face-cell')).toHaveLength(1));
  });
  it('"Not this person" rejects, and says it cannot be undone before and after', async () => {
    await startSelecting();
    await userEvent.click(tick(1));
    await userEvent.click(screen.getByTestId('sug-reject'));
    expect(screen.getByTestId('sug-confirm-note').textContent).toContain('cannot be undone');
    await userEvent.click(screen.getByTestId('sug-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('sug-message').textContent).toContain('cannot be undone'));
    expect(bodies()[0]![0]).toMatchObject({ action: 'reject', person_id: 5 });
  });
  it('Accept strong matches selects scores of 0.75 and more, exactly 0.75 included, and opens the summary', async () => {
    faces = [face(1, 5, 0.75), face(2, 5, 0.7499), face(3, 6, 0.95), face(4, 5, 0.3)];
    await startSelecting();
    await userEvent.click(screen.getByTestId('sug-strong'));
    await screen.findByTestId('sug-confirm-lines');
    expect(count()).toBe('2 selected');
    expect(plain(screen.getByTestId('sug-confirm-total').textContent ?? '')).toBe('Total: 2 faces');
    expect(post).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('sug-confirm-go'));
    await waitFor(() => expect(post).toHaveBeenCalled());
    expect(bodies()[0]!.map((d) => d.face_id)).toEqual([1, 3]);
  });
  it('says so when no suggestion is strong', async () => {
    faces = [face(1, 5, 0.5)];
    await startSelecting();
    await userEvent.click(screen.getByTestId('sug-strong'));
    await waitFor(() => expect(useToasts.getState().toasts.length).toBe(1));
    expect(screen.queryByTestId('sug-confirm-lines')).toBeNull();
  });
  it('sends more than 500 faces in chunks of at most 500', async () => {
    faces = Array.from({ length: 1201 }, (_, i) => face(i + 1));
    await startSelecting();
    await userEvent.click(screen.getByTestId('sug-all'));
    await waitFor(() => expect(count()).toBe('1201 selected'), { timeout: 5000 });
    await userEvent.click(screen.getByTestId('sug-accept'));
    await userEvent.click(screen.getByTestId('sug-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('sug-message').textContent).toContain('Confirmed 1201 faces.'), { timeout: 5000 });
    expect(bodies().map((b) => b.length)).toEqual([500, 500, 201]);
  });
  it('reports stale faces as skipped and keeps nothing of them selected', async () => {
    outcome = (id) => (id === 2 ? 'revision_conflict' : id === 3 ? 'person_merged' : 'applied');
    await startSelecting();
    for (const id of [1, 2, 3]) await userEvent.click(tick(id));
    await userEvent.click(screen.getByTestId('sug-accept'));
    await userEvent.click(screen.getByTestId('sug-confirm-go'));
    const msg = await screen.findByTestId('sug-message');
    await waitFor(() => expect(msg.textContent).toContain('Confirmed 1 face.'));
    expect(msg.textContent).toContain('1 face changed meanwhile and were skipped.');
    expect(msg.textContent).toContain('1 face skipped: the person was merged into another.');
    expect(count()).toBe('0 selected');
  });
});

describe('the photo can still be shown while selecting', () => {
  it('clicking a face picture asks to show its photo and does not tick it; the tick does not show the photo', async () => {
    await startSelecting();
    await userEvent.click(tick(2));
    expect(useReveal.getState().request).toBeNull();
    await userEvent.click(document.querySelector('[data-face-pick="3"]')!);
    expect(useReveal.getState().request).toMatchObject({ assetId: 1003, scope: { all: true }, open: false });
    expect(count()).toBe('1 selected');
    await userEvent.dblClick(document.querySelector('[data-face-pick="4"]')!);
    expect(useReveal.getState().request).toMatchObject({ assetId: 1004, open: true });
    expect(count()).toBe('1 selected');
  });
});
