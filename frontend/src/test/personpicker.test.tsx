import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
const post = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: post },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));

import { PersonPicker } from '../components/FaceParts';
import { nameKey } from '../lib/peopleText';

const person = (id: number, name: string) => ({ id, name, revision: 1, photo_count: 1, confirmed_count: 1, suggested_count: 0, cover_face_id: null });
const ok = (data: unknown) => Promise.resolve({ data, response: { ok: true } });

beforeEach(() => {
  get.mockReset();
  post.mockReset();
});

describe('PersonPicker never adds a person that exists', () => {
  it('while the list loads: "Loading people…", no create button, Enter does nothing', async () => {
    let release: (v: unknown) => void = () => undefined;
    get.mockImplementation(() => new Promise((r) => (release = r)));
    const onPick = vi.fn();
    render(<PersonPicker title="x" onPick={onPick} onClose={() => undefined} />);
    await userEvent.type(screen.getByTestId('picker-search'), 'Maya{Enter}');
    expect(screen.getByTestId('picker-loading').textContent).toBe('Loading people…');
    expect(screen.queryByTestId('picker-create')).toBeNull();
    expect(post).not.toHaveBeenCalled();
    expect(onPick).not.toHaveBeenCalled();
    release({ data: { items: [person(7, 'Maya')] }, response: { ok: true } });
    await waitFor(() => expect(screen.queryByTestId('picker-loading')).toBeNull());
    expect(screen.queryByTestId('picker-create')).toBeNull();
    expect(screen.getAllByTestId('picker-person')).toHaveLength(1);
  });

  it('an unknown name offers to add once the list is loaded', async () => {
    get.mockImplementation(() => ok({ items: [person(7, 'Dana')] }));
    render(<PersonPicker title="x" onPick={() => undefined} onClose={() => undefined} />);
    await screen.findAllByTestId('picker-person');
    await userEvent.type(screen.getByTestId('picker-search'), 'Maya');
    expect(await screen.findByTestId('picker-create')).toBeInTheDocument();
  });

  it('a name that matches an existing person (other case, extra spaces, Hebrew) picks that person and never POSTs', async () => {
    get.mockImplementation(() => ok({ items: [person(7, 'Maya'), person(8, 'אורי כהן')] }));
    for (const [typed, id] of [['  maya ', 7], ['MAYA', 7], ['אורי   כהן', 8]] as const) {
      const onPick = vi.fn();
      const { unmount } = render(<PersonPicker title="x" onPick={onPick} onClose={() => undefined} />);
      await screen.findAllByTestId('picker-person');
      await userEvent.type(screen.getByTestId('picker-search'), typed);
      expect(screen.queryByTestId('picker-create')).toBeNull();
      await userEvent.click(screen.getAllByTestId('picker-person')[0]!);
      await waitFor(() => expect(onPick).toHaveBeenCalledWith(expect.objectContaining({ id })));
      unmount();
    }
    expect(post).not.toHaveBeenCalled();
  });

  it('a load error shows a message with Retry and never offers to add', async () => {
    get.mockImplementation(() => Promise.reject(new Error('offline')));
    render(<PersonPicker title="x" onPick={() => undefined} onClose={() => undefined} />);
    await userEvent.type(screen.getByTestId('picker-search'), 'Maya');
    expect(await screen.findByTestId('picker-load-error')).toBeInTheDocument();
    expect(screen.queryByTestId('picker-create')).toBeNull();
    get.mockImplementation(() => ok({ items: [person(7, 'Maya')] }));
    await userEvent.click(screen.getByTestId('picker-retry'));
    await waitFor(() => expect(screen.queryByTestId('picker-load-error')).toBeNull());
    expect(screen.queryByTestId('picker-create')).toBeNull();
  });

  it('nameKey folds case, spaces and composed forms', () => {
    expect(nameKey('  Le  ON ')).toBe('le on');
    expect(nameKey('é')).toBe('é');
  });
});
