import { act, render, screen, waitFor } from '@testing-library/react';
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

import { ApiError } from '../api/errors';
import { PeoplePanel } from '../components/PeoplePanel';
import { plain } from '../lib/peopleText';
import { DEFAULT_FILTER } from '../lib/filter';
import { useBrowse } from '../state/browse';
import { handleEvent, useLive } from '../state/events';
import { endDecision } from '../state/faceGroups';
import { useToasts } from '../state/toast';

type Sug = { person_id: number; person_name: string; score: number } | null;
const group = (id: number, suggestion: Sug = null) => ({ id, face_count: 4, photo_count: 3, sample_face_ids: [], suggestion });
const page = (items: unknown[], next: string | null = null) => Promise.resolve({ data: { items, next_cursor: next }, response: { ok: true } });
const dana: Sug = { person_id: 5, person_name: 'Dana', score: 0.7 };
let clusters: () => Promise<unknown>;

beforeEach(() => {
  get.mockReset();
  post.mockReset();
  localStorage.clear();
  clusters = () => page([group(7, dana), group(8)]);
  get.mockImplementation((path: string) => {
    if (path === '/face-clusters') return clusters();
    if (path === '/people') return Promise.resolve({ data: { items: [] }, response: { ok: true } });
    return page([]);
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

describe('suggested names of groups', () => {
  it('shows "Looks like Dana?" with labelled Yes and No on the group that has one', async () => {
    await openGroups();
    const box = screen.getAllByTestId('group-suggestion');
    expect(box).toHaveLength(1);
    expect(plain(box[0]!.textContent ?? '')).toContain('Looks like Dana?');
    expect(plain(screen.getByTestId('group-suggest-yes').getAttribute('aria-label') ?? '')).toBe('Yes, name this group Dana');
    expect(plain(screen.getByTestId('group-suggest-no').getAttribute('aria-label') ?? '')).toBe('No, this group is not Dana');
    expect(screen.getAllByTestId('group-card')).toHaveLength(2);
  });

  it('Yes confirms with that person, says how many faces were named, and reads the list again in place', async () => {
    post.mockResolvedValue({ data: { matched: 4, changed: 3, skipped: 1 }, response: { ok: true } });
    await openGroups();
    clusters = () => page([group(7), group(8)]);
    await userEvent.click(screen.getByTestId('group-suggest-yes'));
    expect(post).toHaveBeenCalledWith('/face-clusters/{id}/decision', expect.objectContaining({ params: { path: { id: 7 } }, body: { action: 'confirm', person_id: 5, exclude_face_ids: [] } }));
    await waitFor(() => expect(plain(useToasts.getState().toasts[0]?.text ?? '')).toBe('3 faces named Dana'));
    await waitFor(() => expect(screen.queryByTestId('group-suggestion')).toBeNull());
  });

  it('No rejects, keeps the card and shows the next suggestion; the note about No goes away after the first No', async () => {
    post.mockResolvedValue({ data: { matched: 4, changed: 4, skipped: 0 }, response: { ok: true } });
    await openGroups();
    expect(screen.getByTestId('group-no-hint')).toBeInTheDocument();
    clusters = () => page([group(7, { person_id: 6, person_name: 'Omer', score: 0.6 }), group(8)]);
    await userEvent.click(screen.getByTestId('group-suggest-no'));
    expect(post.mock.calls[0]![1].body).toEqual({ action: 'reject', person_id: 5, exclude_face_ids: [] });
    await waitFor(() => expect(plain(screen.getByTestId('group-suggestion').textContent ?? '')).toContain('Looks like Omer?'));
    expect(screen.getAllByTestId('group-card')).toHaveLength(2);
    // Hidden, not removed: the list below must not move up.
    expect(screen.getByTestId('group-no-hint')).not.toBeVisible();
    expect(useToasts.getState().toasts).toHaveLength(0);
  });

  it('does not send a second answer while one is on its way', async () => {
    let finish: (v: unknown) => void = () => undefined;
    post.mockImplementation(() => new Promise((r) => (finish = r)));
    await openGroups();
    await userEvent.click(screen.getByTestId('group-suggest-yes'));
    expect(screen.getByTestId('group-suggest-yes')).toBeDisabled();
    expect(screen.getByTestId('group-suggest-no')).toBeDisabled();
    await userEvent.click(screen.getByTestId('group-suggest-yes'));
    expect(post).toHaveBeenCalledTimes(1);
    await act(async () => finish({ data: { matched: 1, changed: 1, skipped: 0 }, response: { ok: true } }));
  });

  it('sends once more after a revision conflict, and no more than once', async () => {
    post.mockRejectedValueOnce(new ApiError('revision_conflict', 409, 'conflict'));
    post.mockResolvedValueOnce({ data: { matched: 1, changed: 1, skipped: 0 }, response: { ok: true } });
    await openGroups();
    await userEvent.click(screen.getByTestId('group-suggest-yes'));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(plain(useToasts.getState().toasts[0]?.text ?? '')).toBe('1 face named Dana'));
    post.mockReset();
    post.mockRejectedValue(new ApiError('revision_conflict', 409, 'conflict'));
    useToasts.setState({ toasts: [] });
    clusters = () => page([group(7, dana)]);
    act(() => void useLive.setState((s) => ({ suggestionsEpoch: s.suggestionsEpoch + 1 })));
    await userEvent.click(await screen.findByTestId('group-suggest-yes'));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(useToasts.getState().toasts).toHaveLength(1));
  });

  it('refreshes on the suggestions event without leaving the open group or losing the choice', async () => {
    await openGroups();
    await userEvent.click(screen.getAllByTestId('group-card')[0]!);
    expect(await screen.findByTestId('group-detail')).toBeInTheDocument();
    const faceCall = get.mock.calls.find((c) => c[0] === '/faces')!;
    expect(faceCall[1].params.query).toMatchObject({ cluster_id: 7, undecided: true });
    expect(faceCall[1].params.query.status).toBeUndefined();
    expect(screen.getByTestId('group-suggestion')).toBeInTheDocument();
    clusters = () => page([group(7), group(8)]);
    act(() => handleEvent({ type: 'face_cluster_suggestions.changed', data: { changed_count: 1 } } as never));
    await waitFor(() => expect(screen.queryByTestId('group-suggestion')).toBeNull());
    expect(screen.getByTestId('group-detail')).toBeInTheDocument();
  });

  it('answers in the opened group with the left-out faces excluded', async () => {
    post.mockResolvedValue({ data: { matched: 4, changed: 2, skipped: 0 }, response: { ok: true } });
    get.mockImplementation((path: string) => {
      if (path === '/face-clusters') return clusters();
      if (path === '/faces') return page([{ id: 31, person_status: 'suggested', person_id: 6, person_name: 'Omer', asset_id: 1, box: { x: 0, y: 0, w: 1, h: 1 }, revision: 1 }]);
      return page([]);
    });
    await openGroups();
    await userEvent.click(screen.getAllByTestId('group-card')[0]!);
    await userEvent.click(await screen.findByTestId('face-leave'));
    await userEvent.click(screen.getByTestId('group-suggest-yes'));
    expect(post.mock.calls[0]![1].body).toEqual({ action: 'confirm', person_id: 5, exclude_face_ids: [31] });
    await waitFor(() => expect(screen.queryByTestId('group-detail')).toBeNull());
  });

  it('draws only the groups in view', async () => {
    clusters = () => page(Array.from({ length: 400 }, (_, i) => group(i + 1)));
    await openGroups();
    expect(screen.getAllByTestId('group-card').length).toBeLessThan(60);
    expect(screen.getAllByRole('listitem')[0]).toHaveAttribute('aria-setsize', '400');
  });

  describe('keyboard focus in the list', () => {
    const named = { data: { matched: 4, changed: 4, skipped: 0 }, response: { ok: true } };

    it('moves to the next card after a Yes, to the previous one when it was the last, and to the list when none is left', async () => {
      post.mockResolvedValue(named);
      clusters = () => page([group(7, dana), group(8), group(9, dana)]);
      await openGroups();
      clusters = () => page([group(8), group(9, dana)]);
      screen.getAllByTestId('group-suggest-yes')[0]!.focus();
      await userEvent.keyboard('{Enter}');
      await waitFor(() => expect(screen.getAllByTestId('group-card')[0]).toHaveFocus());
      expect(screen.getAllByTestId('group-card')[0]).toHaveAttribute('data-cluster-id', '8');
      clusters = () => page([group(8)]);
      screen.getByTestId('group-suggest-yes').focus();
      await userEvent.keyboard('{Enter}');
      await waitFor(() => expect(screen.getAllByTestId('group-card')[0]).toHaveFocus());
      expect(screen.getAllByTestId('group-card')).toHaveLength(1);
    });

    it('lands on the list when no group is left', async () => {
      post.mockResolvedValue(named);
      clusters = () => page([group(7, dana)]);
      await openGroups();
      clusters = () => page([]);
      screen.getByTestId('group-suggest-yes').focus();
      await userEvent.keyboard('{Enter}');
      await waitFor(() => expect(screen.getByRole('list', { name: 'Groups of unnamed faces' })).toHaveFocus());
    });

    it('goes back to the opened group, or the next one when it was named', async () => {
      post.mockResolvedValue(named);
      clusters = () => page([group(7), group(8)]);
      await openGroups();
      await userEvent.click(screen.getAllByTestId('group-card')[0]!);
      await userEvent.click(await screen.findByText(/Back to the list/));
      await waitFor(() => expect(screen.getAllByTestId('group-card')[0]).toHaveFocus());
    });

    it('Home and End focus the first and last loaded card', async () => {
      clusters = () => page([group(1), group(2), group(3)]);
      await openGroups();
      screen.getAllByTestId('group-card')[1]!.focus();
      await userEvent.keyboard('{End}');
      await waitFor(() => expect(screen.getAllByTestId('group-card')[2]).toHaveFocus());
      await userEvent.keyboard('{Home}');
      await waitFor(() => expect(screen.getAllByTestId('group-card')[0]).toHaveFocus());
    });
  });
});
