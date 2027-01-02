import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const get = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { GET: get, POST: vi.fn() },
  call: (p: Promise<unknown>) => p.then((r: unknown) => (r as { data: unknown }).data),
}));
vi.mock('../data/people', async (orig) => ({ ...(await orig<object>()), useFaceImage: () => ({ url: null, failed: false }) }));

import { PeoplePanel } from '../components/PeoplePanel';
import { personCountsText } from '../lib/personCounts';
import { useBrowse } from '../state/browse';

const person = (id: number, name: string, photo_count: number, video_count: number, probable_video_count: number) => ({
  id, name, revision: 1, photo_count, video_count, probable_video_count, confirmed_count: photo_count, suggested_count: 0, cover_face_id: null,
});

describe('probable videos of a person', () => {
  beforeEach(() => {
    get.mockReset();
    useBrowse.getState().clearFilters();
  });
  it('the count text keeps guesses apart from videos', () => {
    expect(personCountsText({ photo_count: 120, video_count: 3, probable_video_count: 5 })).toBe('120 photos, 3 videos, 5 probable videos');
    expect(personCountsText({ photo_count: 4, video_count: 0, probable_video_count: 2 })).toBe('4 photos, 2 probable videos');
  });
  it('the link sets exactly person_ids, media_kind video and include_probable_videos', async () => {
    get.mockImplementation(() => Promise.resolve({ data: { items: [person(1, 'Dana', 9, 0, 2), person(2, 'Ben', 5, 1, 0)], next_cursor: null } }));
    render(<PeoplePanel />);
    await screen.findAllByTestId('person-row');
    expect(screen.getAllByTestId('person-probable-link')).toHaveLength(1);
    await userEvent.click(screen.getByTestId('person-probable-link'));
    const f = useBrowse.getState().filter;
    expect(f.person_ids).toEqual([1]);
    expect(f.media_kind).toBe('video');
    expect(f.include_probable_videos).toBe(true);
  });
  it('the person page shows the same counts, with the probable part as a link', async () => {
    get.mockImplementation((path: string) => Promise.resolve({ data: path === '/people/{id}' ? person(1, 'Dana', 9, 3, 2) : { items: [person(1, 'Dana', 9, 3, 2)], next_cursor: null } }));
    render(<PeoplePanel />);
    await userEvent.click((await screen.findAllByTestId('person-row'))[0]!);
    const counts = await screen.findByTestId('person-counts');
    expect(counts.textContent).toBe('9 photos, 3 videos, 2 probable videos');
    const link = counts.querySelector('[data-testid="person-probable-link"]') as HTMLElement;
    expect(link.tabIndex).toBe(0);
    expect(link.getAttribute('aria-label')).toBe('Show the probable videos of Dana');
    link.focus();
    await userEvent.keyboard('{Enter}');
    expect(useBrowse.getState().filter.include_probable_videos).toBe(true);
  });
  it('showing a person plainly never sends the field', () => {
    useBrowse.getState().showPerson(1);
    expect(useBrowse.getState().filter.include_probable_videos).toBeUndefined();
    expect(useBrowse.getState().filter.person_ids).toEqual([1]);
  });
  it('photos and videos are links too; the row itself still opens the person', async () => {
    get.mockImplementation((path: string) => Promise.resolve({ data: path === '/people/{id}' ? person(1, 'Dana', 9, 3, 2) : { items: [person(1, 'Dana', 9, 3, 2)], next_cursor: null } }));
    render(<PeoplePanel />);
    const row = (await screen.findAllByTestId('person-row'))[0]!;
    const photos = row.querySelector('[data-testid="person-photos-link"]') as HTMLElement;
    expect(photos.textContent).toBe('9 photos');
    expect(photos.getAttribute('aria-label')).toBe('Show the photos of Dana');
    expect(photos.tabIndex).toBe(0);
    await userEvent.click(photos);
    expect(screen.queryByTestId('person-detail')).toBeNull();
    expect(useBrowse.getState().filter).toMatchObject({ person_ids: [1], media_kind: 'image' });
    const videos = row.querySelector('[data-testid="person-videos-link"]') as HTMLElement;
    expect(videos.getAttribute('aria-label')).toBe('Show the videos of Dana');
    await userEvent.click(videos);
    expect(useBrowse.getState().filter).toMatchObject({ person_ids: [1], media_kind: 'video' });
    expect(useBrowse.getState().filter.include_probable_videos).toBeUndefined();
    await userEvent.click(row.querySelector('.name')!);
    expect(await screen.findByTestId('person-detail')).toBeInTheDocument();
    const page = screen.getByTestId('person-counts');
    expect(page.textContent).toBe('9 photos, 3 videos, 2 probable videos');
    (page.querySelector('[data-testid="person-videos-link"]') as HTMLElement).focus();
    await userEvent.keyboard('{Enter}');
    expect(useBrowse.getState().filter).toMatchObject({ person_ids: [1], media_kind: 'video' });
    await userEvent.click(page.querySelector('[data-testid="person-photos-link"]')!);
    expect(useBrowse.getState().filter.media_kind).toBe('image');
  });
});
