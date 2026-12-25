import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: post },
  call: (p: Promise<unknown>) =>
    p.then((r: unknown) => {
      const res = r as { data: unknown; error?: { code: string; message: string }; response: { ok: boolean; status?: number } };
      return res.data;
    }),
}));
vi.mock('../data/people', async (orig) => ({ ...(await orig<object>()), useFaceImage: () => ({ url: null, failed: false }) }));

import { ApiError } from '../api/errors';
import { PeoplePanel } from '../components/PeoplePanel';
import { DEFAULT_FILTER } from '../lib/filter';
import { plain } from '../lib/peopleText';
import { useBrowse } from '../state/browse';
import { handleEvent, useLive } from '../state/events';
import { endDecision } from '../state/faceGroups';
import { useNav } from '../state/nav';
import { useToasts } from '../state/toast';

type Sug = { person_id: number; person_name: string; score: number } | null;
const DANA: Sug = { person_id: 5, person_name: 'Dana', score: 0.9 };
const OMER: Sug = { person_id: 6, person_name: 'Omer', score: 0.8 };
const group = (id: number, suggestion: Sug = null, faces = 4) => ({ id, face_count: faces, photo_count: 3, sample_face_ids: [], suggestion });
const ok = (data: unknown) => Promise.resolve({ data, response: { ok: true } });
const named = (changed = 4, skipped = 0) => ok({ matched: changed + skipped, changed, skipped });

let list: ReturnType<typeof group>[];
const ids = () => screen.getAllByTestId('group-card').map((c) => c.getAttribute('data-cluster-id'));
const sentIds = () => post.mock.calls.map((c) => (c[1] as { params: { path: { id: number } } }).params.path.id);
const sentBodies = () => post.mock.calls.map((c) => (c[1] as { body: unknown }).body);

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  localStorage.clear();
  list = [group(1, DANA), group(2, DANA, 3), group(3, OMER, 5), group(4, DANA), group(5), group(6)];
  get.mockImplementation((path: string) => {
    if (path === '/face-clusters') return ok({ items: list, next_cursor: null });
    if (path === '/people') return ok({ items: [] });
    return ok({ items: [], next_cursor: null });
  });
  // A decision takes the group out of the list (a No keeps it, see the tests).
  post.mockImplementation((_p: string, o: { params: { path: { id: number } } }) => {
    list = list.filter((g) => g.id !== o.params.path.id);
    return named();
  });
  useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', mode: 'browse', similarTo: null });
  useToasts.setState({ toasts: [] });
  endDecision();
});

async function openGroups() {
  render(<PeoplePanel />);
  await userEvent.click(screen.getByTestId('people-view-groups'));
  await screen.findAllByTestId('group-card');
}
async function startSelecting() {
  await openGroups();
  await userEvent.click(screen.getByTestId('groups-select'));
}
const count = () => screen.getByTestId('groups-selected-count').textContent;
const box = (id: number) => document.querySelector<HTMLInputElement>(`input[data-testid="group-pick"][data-cluster-id="${id}"]`)!;

describe('selecting several groups', () => {
  it('gives a labelled checkbox to every group, named or not', async () => {
    await startSelecting();
    expect(screen.getAllByTestId('group-pick')).toHaveLength(6);
    expect(box(5).getAttribute('aria-label')).toBe('Select the group of 4 faces');
    expect(plain(box(3).getAttribute('aria-label') ?? '')).toBe('Select the group of 5 faces that looks like Omer');
    await userEvent.click(box(1));
    await userEvent.click(box(3));
    expect(count()).toBe('2 selected');
    await userEvent.click(box(1));
    expect(count()).toBe('1 selected');
  });

  it('Shift+click and Shift+Space select the range between the last two, every group in between', async () => {
    list = [group(1, DANA), group(2), group(3, DANA), group(4, OMER), group(5, DANA), group(6, DANA)];
    await startSelecting();
    const user = userEvent.setup();
    await user.click(box(1));
    await user.keyboard('{Shift>}');
    await user.click(box(4));
    await user.keyboard('{/Shift}');
    expect(count()).toBe('4 selected');
    expect([1, 2, 3, 4].every((id) => box(id).checked)).toBe(true);
    // Shift+Space on another box ranges from the last clicked (4) to 6.
    box(6).focus();
    await user.keyboard('{Shift>} {/Shift}');
    expect(count()).toBe('6 selected');
    expect(box(5).checked).toBe(true);
    expect(box(6).checked).toBe(true);
  });

  it('keeps the selection while a group is open, and the open group still has its faces', async () => {
    await startSelecting();
    await userEvent.click(box(2));
    await userEvent.click(screen.getAllByTestId('group-card')[0]!);
    expect(await screen.findByTestId('group-detail')).toBeInTheDocument();
    await userEvent.click(screen.getByText(/Back to the list/));
    await screen.findAllByTestId('group-card');
    expect(count()).toBe('1 selected');
    expect(box(2).checked).toBe(true);
  });

  it('Esc leaves selection mode and clears it, but not while the dialog is open', async () => {
    await startSelecting();
    await userEvent.click(box(1));
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(screen.getByTestId('groups-select-bar')).toBeInTheDocument();
    expect(count()).toBe('1 selected');
    box(1).focus();
    await userEvent.keyboard('{Escape}');
    expect(screen.queryByTestId('groups-select-bar')).toBeNull();
    expect(screen.queryByTestId('group-pick')).toBeNull();
  });

  it('Esc while the viewer is open leaves the selection alone', async () => {
    await startSelecting();
    await userEvent.click(box(1));
    box(1).focus();
    useNav.setState({ viewerId: 1 });
    await userEvent.keyboard('{Escape}');
    expect(count()).toBe('1 selected');
    useNav.setState({ viewerId: null });
  });

  it('"Select all suggested" stops loading at the first group without a suggestion', async () => {
    const pages: Record<string, { items: unknown[]; next_cursor: string | null }> = {
      first: { items: [group(1, DANA), group(2, DANA)], next_cursor: 'c2' },
      c2: { items: [group(3, OMER), group(4, DANA)], next_cursor: 'c3' },
      c3: { items: [group(5), group(6)], next_cursor: 'c4' },
      c4: { items: [group(7)], next_cursor: null },
    };
    get.mockImplementation((path: string, o: { params: { query: { cursor?: string } } }) => {
      if (path === '/face-clusters') return ok(pages[o.params.query.cursor ?? 'first']);
      return ok({ items: [] });
    });
    await startSelecting();
    await userEvent.click(screen.getByTestId('groups-select-all'));
    await waitFor(() => expect(count()).toBe('4 selected'));
    const cursors = get.mock.calls.filter((c) => c[0] === '/face-clusters').map((c) => c[1].params.query.cursor);
    expect(cursors).toEqual([undefined, 'c2', 'c3']);
    await userEvent.click(screen.getByTestId('groups-select-clear'));
    expect(count()).toBe('0 selected');
  });

  it('deselects a group whose suggestion changed and says how many', async () => {
    await startSelecting();
    await userEvent.click(box(1));
    await userEvent.click(box(3));
    await userEvent.click(box(4));
    list = [group(1, DANA), group(2, DANA, 3), group(3, DANA, 5), group(4), group(5), group(6)];
    act(() => handleEvent({ type: 'face_cluster_suggestions.changed', data: { changed_count: 2 } } as never));
    await waitFor(() => expect(count()).toBe('1 selected'));
    expect(screen.getByTestId('groups-message').textContent).toBe('2 groups deselected because the suggestion changed.');
  });
});

describe('answering the selected groups', () => {
  async function select(...which: number[]) {
    await startSelecting();
    for (const id of which) await userEvent.click(box(id));
  }

  it('asks first: one line per person, a total, and the note that naming has no undo', async () => {
    await select(1, 2, 3);
    await userEvent.click(screen.getByTestId('groups-accept'));
    const lines = within(screen.getByTestId('groups-confirm-lines')).getAllByRole('listitem').map((l) => plain(l.textContent ?? ''));
    expect(lines).toEqual(['Dana: 2 groups, 7 faces', 'Omer: 1 group, 5 faces']);
    expect(screen.getByTestId('groups-confirm-total').textContent).toBe('Total: 3 groups, 12 faces');
    expect(screen.getByTestId('groups-confirm-note').textContent).toBe('Naming faces has no undo.');
    expect(post).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId('groups-confirm-cancel'));
    expect(post).not.toHaveBeenCalled();
    expect(count()).toBe('3 selected');
  });

  it('closes the dialog when the groups are rebuilt while it is open', async () => {
    await select(1, 2);
    await userEvent.click(screen.getByTestId('groups-accept'));
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    act(() => handleEvent({ type: 'face_clusters.changed', data: {} } as never));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(post).not.toHaveBeenCalled();
    expect(count()).toBe('0 selected');
  });

  it('shows and sends only what is still selected when a suggestion changes under the open dialog', async () => {
    await select(1, 3);
    await userEvent.click(screen.getByTestId('groups-accept'));
    expect(screen.getByTestId('groups-confirm-total').textContent).toBe('Total: 2 groups, 9 faces');
    list = [group(1, DANA), group(2, DANA, 3), group(3), group(4, DANA), group(5), group(6)];
    act(() => handleEvent({ type: 'face_cluster_suggestions.changed', data: { changed_count: 1 } } as never));
    await waitFor(() => expect(screen.getByTestId('groups-confirm-total').textContent).toBe('Total: 1 group, 4 faces'));
    const lines = within(screen.getByTestId('groups-confirm-lines')).getAllByRole('listitem').map((l) => plain(l.textContent ?? ''));
    expect(lines).toEqual(['Dana: 1 group, 4 faces']);
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toBe('Named 4 faces in 1 group.'));
    expect(sentIds()).toEqual([1]);
  });

  it('after the confirmation sends the seen person to each group in order, then shows one message and no toasts', async () => {
    await select(3, 1, 2);
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toBe('Named 12 faces in 3 groups.'));
    // List order, not the order of clicking.
    expect(sentIds()).toEqual([1, 2, 3]);
    expect(sentBodies()).toEqual([
      { action: 'confirm', person_id: 5, exclude_face_ids: [] },
      { action: 'confirm', person_id: 5, exclude_face_ids: [] },
      { action: 'confirm', person_id: 6, exclude_face_ids: [] },
    ]);
    expect(count()).toBe('0 selected');
    expect(useToasts.getState().toasts).toHaveLength(0);
    // One list read at the end, none after every group.
    expect(get.mock.calls.filter((c) => c[0] === '/face-clusters').length).toBeLessThanOrEqual(3);
  });

  it('does not jump the main window to a person', async () => {
    await select(1, 2);
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toContain('Named'));
    expect(useBrowse.getState().filter.person_ids).toBeUndefined();
  });

  it('shows the progress, blocks a second start and the per-group buttons while it runs, and Stop ends it after the request in flight', async () => {
    const finish: ((v: unknown) => void)[] = [];
    post.mockImplementation(() => new Promise((r) => finish.push(r)));
    await select(1, 2, 4);
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('groups-run-progress').textContent).toBe('0 of 3 groups'));
    // The run row takes the place of the Accept and Reject row.
    expect(screen.getByTestId('groups-accept')).not.toBeVisible();
    expect(screen.getByTestId('groups-reject')).not.toBeVisible();
    expect(screen.getByTestId('groups-select-all')).toBeDisabled();
    expect(screen.getByTestId('groups-select')).toBeDisabled();
    expect(box(1)).toBeDisabled();
    for (const b of screen.getAllByTestId('group-suggest-yes')) expect(b).toBeDisabled();
    for (const b of screen.getAllByTestId('group-suggest-no')) expect(b).toBeDisabled();
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(post).toHaveBeenCalledTimes(1);
    await userEvent.click(screen.getByTestId('groups-run-stop'));
    expect(screen.getByTestId('groups-run-stop')).toBeDisabled();
    await act(async () => finish[0]!(await named()));
    await waitFor(() => expect(screen.queryByTestId('groups-run')).toBeNull());
    expect(post).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('groups-message').textContent).toBe('Named 4 faces in 1 group. Stopped. Not finished: 2 groups. They stay selected.');
    expect(count()).toBe('2 selected');
  });

  it('skips a group whose suggestion changed during the run and leaves it unselected', async () => {
    let finishFirst: (v: unknown) => void = () => undefined;
    post.mockImplementationOnce(() => new Promise((r) => (finishFirst = r)));
    await select(1, 2, 4);
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    // The rerun of the suggestions moves group 2 to Omer while group 1 is on its way.
    list = [group(1, DANA), group(2, OMER, 3), group(4, DANA), group(5), group(6), group(3, OMER, 5)];
    act(() => handleEvent({ type: 'face_cluster_suggestions.changed', data: { changed_count: 1 } } as never));
    await waitFor(() => expect(screen.getAllByTestId('group-suggest-yes').length).toBeGreaterThan(0));
    await act(async () => {
      list = list.filter((g) => g.id !== 1);
      finishFirst(await named());
    });
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toContain('suggestion changed: 1'));
    expect(sentIds()).toEqual([1, 4]);
    expect(count()).toBe('0 selected');
    expect(box(2).checked).toBe(false);
  });

  it('keeps the groups that failed selected and tells how many', async () => {
    post.mockImplementation((_p: string, o: { params: { path: { id: number } } }) => {
      if (o.params.path.id === 2) return Promise.reject(new ApiError('validation_failed', 422, 'no'));
      list = list.filter((g) => g.id !== o.params.path.id);
      return named();
    });
    await select(1, 2, 4);
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toBe('Named 8 faces in 2 groups. Failed: 1 group. They stay selected.'));
    expect(count()).toBe('1 selected');
    expect(box(2).checked).toBe(true);
    expect(useToasts.getState().toasts).toHaveLength(0);
  });

  it('stops at once when the server cannot be reached', async () => {
    post.mockRejectedValue(new ApiError('network', 0, 'down'));
    await select(1, 2, 4);
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toContain('no connection to the server'));
    expect(post).toHaveBeenCalledTimes(1);
    expect(count()).toBe('3 selected');
  });

  it('clears the selection and says why when the groups are rebuilt during a run', async () => {
    let finishFirst: (v: unknown) => void = () => undefined;
    post.mockImplementationOnce(() => new Promise((r) => (finishFirst = r)));
    await select(1, 2, 4);
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    act(() => handleEvent({ type: 'face_clusters.changed', data: {} } as never));
    await act(async () => finishFirst(await named()));
    await waitFor(() => expect(screen.queryByTestId('groups-run')).toBeNull());
    expect(post).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('groups-message').textContent).toContain('the groups were rebuilt, so the selection was cleared');
    expect(count()).toBe('0 selected');
  });

  it('counts a group that is gone (404) as gone, with no toast', async () => {
    post.mockImplementation((_p: string, o: { params: { path: { id: number } } }) => {
      if (o.params.path.id === 1) return Promise.reject(new ApiError('not_found', 404, 'gone'));
      list = list.filter((g) => g.id !== o.params.path.id);
      return named();
    });
    await select(1, 2);
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toBe('Named 4 faces in 1 group. No longer there: 1 group.'));
    expect(useToasts.getState().toasts).toHaveLength(0);
    expect(count()).toBe('0 selected');
  });

  it('"Not these people" says the answer cannot be undone, sends reject, and a group with a new suggestion comes back unselected', async () => {
    post.mockImplementation((_p: string, o: { params: { path: { id: number } } }) => {
      // The next best suggestion for group 1 is Omer; group 2 has none left.
      list = list.map((g) => (g.id === o.params.path.id ? { ...g, suggestion: o.params.path.id === 1 ? OMER : null } : g));
      return named();
    });
    await select(1, 2);
    await userEvent.click(screen.getByTestId('groups-reject'));
    expect(screen.getByTestId('groups-confirm-note').textContent).toContain('cannot be undone');
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toBe('Said no to 2 groups.'));
    expect(sentBodies()).toEqual([
      { action: 'reject', person_id: 5, exclude_face_ids: [] },
      { action: 'reject', person_id: 5, exclude_face_ids: [] },
    ]);
    expect(count()).toBe('0 selected');
    expect(box(1).checked).toBe(false);
    expect(plain(screen.getAllByTestId('group-suggestion')[0]!.textContent ?? '')).toContain('Looks like Omer?');
    expect(ids()).toContain('1');
  });
});

describe('reconnect and layout', () => {
  const resync = () => act(() => void useLive.setState((st) => ({ epoch: st.epoch + 1, peopleEpoch: st.peopleEpoch + 1, clustersEpoch: st.clustersEpoch + 1 })));

  it('keeps the hint in place when the first group is ticked', async () => {
    await startSelecting();
    const hint = screen.getByTestId('groups-select-hint');
    expect(hint.closest('[data-testid="groups-select-bar"]')).toBeNull();
    await userEvent.click(box(1));
    expect(screen.getByTestId('groups-select-hint')).toBe(hint);
    expect(hint.textContent).toContain('Shift+click');
  });

  it('a plain resync keeps the selection and the dialog, and reads the list in place', async () => {
    list = Array.from({ length: 120 }, (_, i) => group(i + 1, DANA));
    await startSelecting();
    await userEvent.click(box(1));
    await userEvent.click(box(2));
    await userEvent.click(screen.getByTestId('groups-accept'));
    resync();
    await waitFor(() => expect(get.mock.calls.filter((c) => c[0] === '/face-clusters').length).toBeGreaterThan(1));
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(count()).toBe('2 selected');
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toBe(''));
    await userEvent.click(screen.getByTestId('groups-confirm-cancel'));
    expect(screen.getAllByTestId('group-card').length).toBeGreaterThan(5);
  });

  it('after a resync drops selected groups that are gone (rebuilt while offline) and says so, without clearing the rest', async () => {
    await startSelecting();
    await userEvent.click(box(1));
    await userEvent.click(box(2));
    await userEvent.click(box(3));
    // Groups 1 and 2 have new IDs now; 3 is the same.
    list = [group(11, DANA), group(12, DANA, 3), group(3, OMER, 5), group(4, DANA), group(5), group(6)];
    resync();
    await waitFor(() => expect(count()).toBe('1 selected'));
    expect(screen.getByTestId('groups-message').textContent).toBe('The connection came back. 2 groups deselected: no longer in the list or another suggestion.');
    expect(box(3).checked).toBe(true);
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(sentIds()).toEqual([3]);
  });

  it('says "1 group" and "1 face" in the singular', async () => {
    await select1();
    await userEvent.click(screen.getByTestId('groups-accept'));
    expect(screen.getByTestId('groups-confirm-total').textContent).toBe('Total: 1 group, 4 faces');
  });

  async function select1() {
    await startSelecting();
    await userEvent.click(box(1));
  }

  it('after a reconnect with the groups rebuilt meanwhile: nothing stale stays selected or is sent, even when the first look fails and events race', async () => {
    list = Array.from({ length: 30 }, (_, i) => group(i + 1, DANA));
    await startSelecting();
    await userEvent.click(screen.getByTestId('groups-select-all'));
    await waitFor(() => expect(count()).toBe('30 selected'));
    // The server was down, the groups were rebuilt (new IDs) and the rebuilt event was lost.
    list = Array.from({ length: 30 }, (_, i) => group(i + 101, DANA));
    let failures = 1;
    const normal = get.getMockImplementation()!;
    get.mockImplementation((path: string, o: unknown) => {
      if (path === '/face-clusters' && failures-- > 0) return Promise.reject(new ApiError('network', 0, 'starting'));
      return normal(path, o);
    });
    act(() => {
      useLive.setState({ connection: 'waiting' });
      useLive.setState((st) => ({ connection: 'live', epoch: st.epoch + 1, setsEpoch: st.setsEpoch + 1, peopleEpoch: st.peopleEpoch + 1, clustersEpoch: st.clustersEpoch + 1 }));
      // What follows a reconnect: a resync and the suggestions rerun, while the first look is on its way.
      handleEvent({ type: 'resync', data: { reason: 'bulk_change' } } as never);
      handleEvent({ type: 'face_cluster_suggestions.changed', data: { changed_count: 30 } } as never);
    });
    // Until every selected group was looked for, nothing can be sent.
    expect(screen.getByTestId('groups-accept')).toBeDisabled();
    await waitFor(() => expect(count()).toBe('0 selected'), { timeout: 8000 });
    expect(screen.getByTestId('groups-message').textContent).toBe('The connection came back. 30 groups deselected: no longer in the list or another suggestion.');
    expect(post).not.toHaveBeenCalled();
  }, 15000);

  it('keeps the selection while the check keeps failing, and sends nothing meanwhile', async () => {
    await startSelecting();
    await userEvent.click(box(1));
    const normal = get.getMockImplementation()!;
    get.mockImplementation((path: string, o: unknown) => (path === '/face-clusters' ? Promise.reject(new ApiError('network', 0, 'down')) : normal(path, o)));
    resync();
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toContain('Checking the groups'));
    expect(count()).toBe('1 selected');
    expect(screen.getByTestId('groups-accept')).toBeDisabled();
    expect(post).not.toHaveBeenCalled();
  });

  it('replaces the "no connection" note when the connection is back, keeping the count', async () => {
    post.mockRejectedValue(new ApiError('network', 0, 'down'));
    await startSelecting();
    await userEvent.click(box(1));
    await userEvent.click(box(2));
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toContain('no connection to the server'));
    resync();
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toBe('The connection is back. 2 groups still selected.'));
    expect(count()).toBe('2 selected');
  });

  it('keeps the message line in place, empty or not', async () => {
    await startSelecting();
    expect(screen.getByTestId('groups-message').textContent).toBe('');
    expect(screen.getByTestId('groups-message')).not.toHaveAttribute('hidden');
  });

  it('sends one answer for two very fast clicks on Yes', async () => {
    await openGroups();
    const yes = screen.getAllByTestId('group-suggest-yes')[0]!;
    fireEvent.click(yes);
    fireEvent.click(yes);
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(useToasts.getState().toasts.length).toBeGreaterThan(0));
    expect(post).toHaveBeenCalledTimes(1);
  });

  it('after a decision the next card takes focus without scrolling and the scroll position is left alone', async () => {
    list = Array.from({ length: 400 }, (_, i) => group(i + 1, DANA));
    await openGroups();
    // Without the real panel the list's parent is the scroller.
    const box = screen.getByRole('list', { name: 'Groups of unnamed faces' }).parentElement as HTMLElement;
    // jsdom has no scrolling the virtual list follows, so this checks only that nothing writes the scroll position.
    const cards = screen.getAllByTestId('group-card');
    const target = cards[3]!;
    const nextId = cards[4]!.getAttribute('data-cluster-id');
    const yes = within(target.closest('li')!).getByTestId('group-suggest-yes');
    const focusSpy = vi.spyOn(HTMLElement.prototype, 'focus');
    await userEvent.click(yes);
    await waitFor(() => expect(screen.getAllByTestId('group-card').some((c) => c.getAttribute('data-cluster-id') === nextId && c === document.activeElement)).toBe(true));
    expect(box.scrollTop).toBe(0);
    expect(focusSpy.mock.calls.every((c) => (c[0] as FocusOptions | undefined)?.preventScroll === true || c[0] === undefined)).toBe(true);
    focusSpy.mockRestore();
  });

  it('does not scroll to the top when the run ends', async () => {
    const focusSpy = vi.spyOn(HTMLElement.prototype, 'focus');
    await startSelecting();
    await userEvent.click(box(1));
    await userEvent.click(screen.getByTestId('groups-accept'));
    await userEvent.click(screen.getByTestId('groups-confirm-go'));
    await waitFor(() => expect(screen.getByTestId('groups-message').textContent).toContain('Named'));
    const toggle = screen.getByTestId('groups-select');
    const calls = focusSpy.mock.contexts.map((ctx, i) => [ctx, focusSpy.mock.calls[i]![0]] as const).filter(([ctx]) => ctx === toggle);
    expect(calls.length).toBeGreaterThan(0);
    expect((calls[calls.length - 1]![1] as FocusOptions | undefined)?.preventScroll).toBe(true);
    focusSpy.mockRestore();
  });

  it('after a No that sorts the group away, the focus goes to the card now at its place', async () => {
    list = Array.from({ length: 20 }, (_, i) => group(i + 1, DANA));
    post.mockImplementation((_p: string, o: { params: { path: { id: number } } }) => {
      const moved = list.find((g) => g.id === o.params.path.id)!;
      list = [...list.filter((g) => g.id !== moved.id), { ...moved, suggestion: null }];
      return named();
    });
    await openGroups();
    const no = within(screen.getAllByTestId('group-card')[5]!.closest('li')!).getByTestId('group-suggest-no');
    no.focus();
    await userEvent.keyboard('{Enter}');
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getAllByTestId('group-card')[5]).toHaveFocus());
    expect(screen.getAllByTestId('group-card')[5]!.getAttribute('data-cluster-id')).toBe('7');
  });

  it('keeps the first No note in place (hidden) after the first No', async () => {
    post.mockImplementation(() => named());
    await openGroups();
    expect(screen.getByTestId('group-no-hint')).toBeVisible();
    await userEvent.click(screen.getAllByTestId('group-suggest-no')[0]!);
    await waitFor(() => expect(screen.getByTestId('group-no-hint')).not.toBeVisible());
    expect(screen.getByTestId('group-no-hint')).toBeInTheDocument();
  });

  it('Load more keeps its focus while loading and does not disable the button', async () => {
    const pages: Record<string, { items: unknown[]; next_cursor: string | null }> = {
      first: { items: [group(1, DANA), group(2, DANA)], next_cursor: 'c2' },
      c2: { items: [group(3, DANA)], next_cursor: null },
    };
    get.mockImplementation((path: string, o: { params: { query: { cursor?: string } } }) => (path === '/face-clusters' ? ok(pages[o.params.query.cursor ?? 'first']) : ok({ items: [] })));
    await openGroups();
    const more = screen.getByTestId('groups-more');
    more.focus();
    await userEvent.keyboard('{Enter}');
    await waitFor(() => expect(screen.getAllByTestId('group-card')).toHaveLength(3));
    // The button is gone at the end of the list: the focus is on the list, not on the page.
    await waitFor(() => expect(screen.getByRole('list', { name: 'Groups of unnamed faces' })).toHaveFocus());
    expect(more).not.toHaveAttribute('disabled');
  });
});
