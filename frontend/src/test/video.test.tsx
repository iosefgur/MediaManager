/**
 * Videos in the app: tiles, viewer and Play, the player setting, the media kind filter, the wording
 * of counts, the scan notice, and the slideshow that skips videos. The scenarios at the end run the
 * real Library against a fake server with one fixed, invented list (agents.md section 8): exact
 * requests, exact counts and exact ids. Existing search scenarios are in searchscenarios.test.tsx
 * and are not touched.
 *
 * The invented list: ids 1..10, newest first. Videos are 3 (0:42) and 7 (1:02:05). Tag "beach" is on
 * 2, 3 and 5; file names clip_<id>.mp4 for videos and img_<id>.jpg for photos.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

const post = vi.hoisted(() => vi.fn());
const get = vi.hoisted(() => vi.fn());
const start = vi.hoisted(() => vi.fn());
vi.mock('../api/client', async (orig) => ({
  ...(await orig<object>()),
  api: { POST: post, GET: get, PUT: vi.fn() },
  call: async (p: Promise<{ data?: unknown; error?: { code?: string; message?: string }; response: { ok?: boolean; status: number } }>) => {
    const r = await p;
    if (r.response.status >= 200 && r.response.status < 300) return r.data;
    const { ApiError } = await import('../api/errors');
    throw new ApiError((r.error?.code ?? 'unknown') as 'unknown', r.response.status, r.error?.message ?? 'x');
  },
}));
const fetched = vi.hoisted(() => [] as number[]);
vi.mock('../data/images', () => ({
  thumbs: { cached: () => undefined, request: vi.fn(() => () => undefined) },
  fetchImage: vi.fn((id: number) => {
    fetched.push(id);
    return Promise.resolve({ state: 'ready', url: `blob:photo-${id}` });
  }),
}));
vi.mock('../data/previews', () => ({ loadViewerImage: vi.fn(() => new Promise(() => undefined)) }));
vi.mock('../data/decode', () => ({ ensureDecoded: () => Promise.resolve(), forgetDecoded: () => undefined, isDecoded: () => true }));
vi.mock('../platform/player', async (orig) => ({ ...(await orig<object>()), startPlayer: start }));

import type { AssetSummary } from '../api/types';
import { FilterBar } from '../components/FilterBar';
import { Header } from '../components/Header';
import { InfoPanel } from '../components/InfoPanel';
import { Library } from '../components/Library';
import { noticeText, ScanNotice } from '../components/ScanNotice';
import { PlayerTab } from '../components/Settings';
import { SlidePlayer } from '../components/Slideshow';
import { StatusBar } from '../components/StatusBar';
import { Viewer } from '../components/Viewer';
import { sumTimeline } from '../data/timeline';
import { countInfo, countText, itemsText } from '../lib/listCount';
import { DEFAULT_FILTER, isNarrowed, normalizeFilter } from '../lib/filter';
import { formatDuration, isStreamPath, isVideo, mediaKindOf, withMediaKind } from '../lib/video';
import { defaultSlideshow } from '../lib/slideshow';
import { loadSetPhotos } from '../saver/connect';
import { resetBrowse, useBrowse } from '../state/browse';
import { handleEvent, useLive } from '../state/events';
import { useNames } from '../state/names';
import { playVideo } from '../state/play';
import { useScanNotice } from '../state/scanReport';
import { useSelection } from '../state/selection';
import { useSession } from '../state/session';
import { useToasts } from '../state/toast';
import { useUi } from '../state/ui';
import { useNav } from '../state/nav';

class RO {
  observe() {}
  disconnect() {}
  unobserve() {}
}
vi.stubGlobal('ResizeObserver', RO);
Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => 1000 });
Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get: () => 20000 });

const TOKEN = 'a'.repeat(43);
const LINK = `/api/v1/stream/${TOKEN}/clip%20one.mp4`;
const ok = (data: unknown, status = 200) => Promise.resolve({ data, response: { ok: true, status } });
const fail = (status: number, code: string) => Promise.resolve({ error: { code, message: code }, response: { ok: false, status } });

const asset = (id: number, over: Partial<AssetSummary> = {}): AssetSummary => ({
  id,
  asset_type: 'image',
  duration_ms: null,
  playback: null,
  width: 10,
  height: 10,
  taken_at: `2024-06-${String(30 - (id - 1)).padStart(2, '0')}T10:00:00`,
  taken_precision: 'day',
  edit_version: 0,
  previews_ready: true,
  read_error: null,
  is_favourite: false,
  rating: null,
  probable_person_ids: [],
  ...over,
});
const video = (id: number, ms: number | null = 42_000, over: Partial<AssetSummary> = {}) => asset(id, { asset_type: 'video', duration_ms: ms, ...over });

beforeEach(() => {
  post.mockReset();
  get.mockReset();
  start.mockReset();
  localStorage.clear();
  useToasts.setState({ toasts: [] });
  useUi.setState({ settings: null });
});
afterEach(() => vi.restoreAllMocks());

describe('video helpers', () => {
  it('formats a length like a player does', () => {
    expect(formatDuration(42_000)).toBe('0:42');
    expect(formatDuration(61_400)).toBe('1:01');
    expect(formatDuration(3_725_000)).toBe('1:02:05');
    expect(formatDuration(400)).toBe('0:01');
    expect(formatDuration(null)).toBeNull();
    expect(formatDuration(0)).toBeNull();
  });
  it('tells videos from images and shows an unknown type like an image', () => {
    expect(isVideo(video(1))).toBe(true);
    expect(isVideo(asset(1))).toBe(false);
    expect(isVideo({ asset_type: 'audio' as 'image' })).toBe(false);
  });
  it('the default media kind is not sent and is not a narrowing', () => {
    expect(normalizeFilter({ versions: 'latest', media_kind: 'all' })).toEqual({ versions: 'latest' });
    expect(normalizeFilter({ versions: 'latest', media_kind: 'video' })).toEqual({ versions: 'latest', media_kind: 'video' });
    expect(isNarrowed({ versions: 'latest', media_kind: 'all' })).toBe(false);
    // Photos only is the starting point, not a narrowing; only Videos is.
    expect(isNarrowed({ versions: 'latest', media_kind: 'image' })).toBe(false);
    expect(isNarrowed({ versions: 'latest', media_kind: 'video' })).toBe(true);
    expect(DEFAULT_FILTER).toEqual({ versions: 'latest', media_kind: 'image' });
    expect(mediaKindOf({})).toBe('all');
    expect(withMediaKind({ versions: 'latest', media_kind: 'image' }, 'all')).toEqual({ versions: 'latest' });
    expect(withMediaKind({ versions: 'latest' }, 'video')).toEqual({ versions: 'latest', media_kind: 'video' });
  });
  it('accepts only the stream link shape', () => {
    expect(isStreamPath(LINK)).toBe(true);
    for (const bad of [`/api/v1/stream/${'a'.repeat(42)}/x.mp4`, `/api/v1/assets/${TOKEN}/x.mp4`, `/api/v1/stream/${TOKEN}/a/b`, `https://x/api/v1/stream/${TOKEN}/x`]) {
      expect(isStreamPath(bad)).toBe(false);
    }
  });
});

describe('wording of counts', () => {
  it('only photos, only videos, both', () => {
    expect(itemsText(120)).toBe('120 photos');
    expect(itemsText(120, 0)).toBe('120 photos');
    expect(itemsText(1, 0)).toBe('1 photo');
    expect(itemsText(8, 8)).toBe('8 videos');
    expect(itemsText(1, 1)).toBe('1 video');
    expect(itemsText(128, 8)).toBe('128 items, 8 of them videos');
  });
  it('comes from the timeline sums', () => {
    const tl = sumTimeline([{ period: '2024-06', count: 100, video_count: 5 }, { period: '2024-05', count: 20, video_count: 2 }], 8, 1);
    expect(tl).toMatchObject({ total: 128, videos: 8 });
    expect(countText(countInfo({ mode: 'browse', search: false, total: tl.total, videos: tl.videos, loaded: 0, more: false }))).toBe('128 items, 8 of them videos');
    expect(countText(countInfo({ mode: 'browse', search: false, total: 120, videos: 0, loaded: 0, more: false }))).toBe('120 photos');
    expect(countText(countInfo({ mode: 'browse', search: false, total: 120, loaded: 0, more: false }))).toBe('120 photos');
  });
});

describe('scan notice', () => {
  it('names videos among the new ones', () => {
    expect(noticeText(12, 2)).toBe('12 new photos, 2 changed');
    expect(noticeText(15, 2, 3)).toBe('12 new photos and 3 videos, 2 changed');
    expect(noticeText(4, 0, 1)).toBe('3 new photos and 1 video');
    expect(noticeText(2, 0, 1)).toBe('1 new photo and 1 video');
    expect(noticeText(3, 0, 3)).toBe('3 new videos');
    expect(noticeText(1, 1, 1)).toBe('1 new video, 1 changed');
    expect(noticeText(0, 4, 0)).toBe('4 changed');
  });
  it('shows it from the report fields', () => {
    useNames.setState({ folders: {}, sourceCount: 1 });
    useScanNotice.setState({ notice: { after: 1, through: 2, added: 15, changed: 2, videosAdded: 3, videosChanged: 1, processing: 0, bySource: [] } });
    render(<ScanNotice />);
    expect(screen.getByTestId('scan-notice').textContent).toContain('12 new photos and 3 videos, 2 changed');
    useScanNotice.setState({ notice: null });
  });
});

describe('tiles', () => {
  it('a video tile has a play mark and the length; a photo tile has neither', async () => {
    post.mockImplementation((path: string) => (path === '/assets/timeline' ? ok({ buckets: [], undated_count: 0, undated_video_count: 0 }) : ok({ items: [video(3), asset(2)], next_cursor: null, prev_cursor: null })));
    get.mockImplementation(() => ok({ items: [] }));
    useBrowse.setState({ filter: { ...DEFAULT_FILTER }, mode: 'browse', search: '' });
    useSession.setState({ server: 'http://srv.invalid', user: { id: 1, username: 'a', display_name: 'A', role: 'member', is_active: true } });
    render(<Library />);
    await waitFor(() => expect(screen.getAllByTestId('grid-cell')).toHaveLength(2));
    const [v, p] = screen.getAllByTestId('grid-cell') as [HTMLElement, HTMLElement];
    expect(v.querySelector('[data-testid="video-mark"]')).not.toBeNull();
    expect(v.querySelector('[data-testid="video-length"]')?.textContent).toBe('0:42');
    expect(v.getAttribute('aria-label')).toContain('Video, 0:42');
    expect(p.querySelector('[data-testid="video-mark"]')).toBeNull();
  });
  it('a video whose picture cannot be made has no play mark under the "cannot be read" text', async () => {
    post.mockImplementation((path: string) => (path === '/assets/timeline' ? ok({ buckets: [], undated_count: 0, undated_video_count: 0 }) : ok({ items: [video(3, 42_000, { read_error: 'corrupt_video' })], next_cursor: null, prev_cursor: null })));
    get.mockImplementation(() => ok({ items: [] }));
    useBrowse.setState({ filter: { ...DEFAULT_FILTER }, mode: 'browse', search: '' });
    render(<Library />);
    await waitFor(() => expect(screen.getAllByTestId('grid-cell')).toHaveLength(1));
    expect(document.querySelector('.video-play')).toBeNull();
  });
});

describe('the viewer with a video', () => {
  const noop = () => undefined;
  const props = { hasMore: false, loadMore: noop, onPatch: noop, onClose: noop };
  let pausedNow = true;
  const playSpy = vi.fn(() => Promise.resolve());
  const pauseSpy = vi.fn();
  let detailPlayback: 'ready' | 'pending' | 'failed' = 'ready';
  beforeEach(() => {
    pausedNow = true;
    playSpy.mockClear();
    pauseSpy.mockClear();
    detailPlayback = 'ready';
    Object.defineProperty(HTMLMediaElement.prototype, 'paused', { configurable: true, get: () => pausedNow });
    HTMLMediaElement.prototype.play = playSpy as unknown as () => Promise<void>;
    HTMLMediaElement.prototype.pause = pauseSpy;
    HTMLMediaElement.prototype.load = vi.fn();
    useSession.setState({ server: 'http://srv.invalid', user: { id: 1, username: 'a', display_name: 'A', role: 'admin', is_active: true } });
    get.mockImplementation(() => ok({ id: 3, playback: detailPlayback, files: [], descriptions: [], faces: [], tags: [], camera: {}, location: null, read_error: null }));
    post.mockImplementation((path: string) => (path === '/assets/{id}/stream-link' ? ok({ url_path: LINK, expires_at: '2030-01-01T00:00:00Z' }, 201) : ok({})));
    start.mockResolvedValue('started');
  });
  const linkBodies = () => post.mock.calls.filter((c) => c[0] === '/assets/{id}/stream-link').map((c) => (c[1] as { body?: unknown }).body);
  const ready = (over: Partial<AssetSummary> = {}) => video(3, 42_000, { playback: 'ready', ...over });

  it('a video offers Play (in the app) and Open in video player, hides editing and similar photos', () => {
    render(<Viewer items={[ready(), asset(2)]} startId={3} {...props} />);
    expect(screen.getByTestId('viewer-play').textContent).toContain('Play');
    expect(screen.getByTestId('viewer-open-external').textContent).toBe('Open in video player');
    expect(screen.getByTestId('viewer-video-note').textContent).toBe('Video, 0:42');
    expect(screen.queryByTestId('viewer-edit')).toBeNull();
    expect(screen.queryByTestId('viewer-similar')).toBeNull();
    expect(screen.queryByTestId('viewer-video-player')).toBeNull();
  });

  it('the Play button plays inside the app: a playback link, a video with controls, nothing to the outside player', async () => {
    render(<Viewer items={[ready()]} startId={3} {...props} />);
    await userEvent.click(screen.getByTestId('viewer-play'));
    const el = (await screen.findByTestId('viewer-video-player')) as HTMLVideoElement;
    await waitFor(() => expect(el.getAttribute('src')).toContain(`/api/v1/stream/${TOKEN}/clip%20one.mp4`));
    expect(el.controls).toBe(true);
    expect(linkBodies()).toEqual([{ kind: 'playback' }]);
    expect(start).not.toHaveBeenCalled();
    expect(screen.queryByTestId('viewer-play')).toBeNull();
  });

  it('Enter plays in the app too', async () => {
    render(<Viewer items={[ready()]} startId={3} {...props} />);
    fireEvent.keyDown(window, { key: 'Enter' });
    expect(await screen.findByTestId('viewer-video-player')).toBeInTheDocument();
    expect(start).not.toHaveBeenCalled();
  });

  it('Space starts the video, then pauses and resumes it; it does not step on', async () => {
    const onNavigate = vi.fn();
    render(<Viewer items={[ready(), asset(2)]} startId={3} {...props} onNavigate={onNavigate} />);
    fireEvent.keyDown(window, { key: ' ' });
    await screen.findByTestId('viewer-video-player');
    pausedNow = false;
    fireEvent.keyDown(window, { key: ' ' });
    expect(pauseSpy).toHaveBeenCalledTimes(1);
    pausedNow = true;
    fireEvent.keyDown(window, { key: ' ' });
    expect(playSpy).toHaveBeenCalledTimes(1);
    expect(screen.getByTestId('viewer-video-player')).toBeInTheDocument();
    expect(onNavigate).not.toHaveBeenCalledWith(2);
  });

  it('on a photo Space still steps to the next one', () => {
    const onNavigate = vi.fn();
    render(<Viewer items={[asset(2), asset(1)]} startId={2} {...props} onNavigate={onNavigate} />);
    fireEvent.keyDown(window, { key: ' ' });
    expect(onNavigate).toHaveBeenLastCalledWith(1);
  });

  it('an arrow key leaves the video: playing stops and the next item shows', async () => {
    render(<Viewer items={[ready(), asset(2)]} startId={3} {...props} />);
    fireEvent.keyDown(window, { key: 'Enter' });
    const el = await screen.findByTestId('viewer-video-player');
    await waitFor(() => expect(el.getAttribute('src')).not.toBeNull());
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    await waitFor(() => expect(screen.queryByTestId('viewer-video-player')).toBeNull());
    expect(pauseSpy).toHaveBeenCalled();
  });

  it('opened from the play mark of a tile it starts playing at once', async () => {
    render(<Viewer items={[ready()]} startId={3} autoPlay {...props} />);
    expect(await screen.findByTestId('viewer-video-player')).toBeInTheDocument();
    expect(linkBodies()).toEqual([{ kind: 'playback' }]);
  });

  it('a double-click on the video plays it in the outside player and stops the one in the app', async () => {
    render(<Viewer items={[ready()]} startId={3} {...props} />);
    fireEvent.keyDown(window, { key: 'Enter' });
    await screen.findByTestId('viewer-video-player');
    post.mockClear();
    fireEvent.doubleClick(screen.getByTestId('viewer-video-player'), { clientY: 10 });
    await waitFor(() => expect(start).toHaveBeenCalledWith(LINK));
    expect(post).toHaveBeenCalledWith('/assets/{id}/stream-link', { params: { path: { id: 3 } } });
    await waitFor(() => expect(screen.queryByTestId('viewer-video-player')).toBeNull());
  });

  it('Open in video player is the outside player', async () => {
    render(<Viewer items={[ready()]} startId={3} {...props} />);
    await userEvent.click(screen.getByTestId('viewer-open-external'));
    await waitFor(() => expect(start).toHaveBeenCalledWith(LINK));
  });

  it('pending: the poster says it is getting ready, offers the outside player, and Enter does not play', async () => {
    detailPlayback = 'pending';
    render(<Viewer items={[ready({ playback: 'pending' })]} startId={3} {...props} />);
    expect(screen.getByTestId('playback-notice-text').textContent).toBe('Getting this video ready…');
    expect(screen.queryByTestId('viewer-play')).toBeNull();
    fireEvent.keyDown(window, { key: 'Enter' });
    expect(screen.queryByTestId('viewer-video-player')).toBeNull();
    expect(linkBodies()).toEqual([]);
    await userEvent.click(screen.getByTestId('viewer-open-external'));
    await waitFor(() => expect(start).toHaveBeenCalledWith(LINK));
  });

  it('failed: says it cannot be played in the app and offers the outside player', () => {
    detailPlayback = 'failed';
    render(<Viewer items={[ready({ playback: 'failed' })]} startId={3} {...props} />);
    expect(screen.getByTestId('playback-notice-text').textContent).toBe('This video cannot be played in the app');
    expect(screen.getByTestId('viewer-open-external')).toBeInTheDocument();
    expect(screen.queryByTestId('viewer-play')).toBeNull();
  });

  it('pending becomes ready when the server says the playback copy was made', async () => {
    detailPlayback = 'pending';
    render(<Viewer items={[ready({ playback: 'pending' })]} startId={3} {...props} />);
    await waitFor(() => expect(screen.getByTestId('playback-notice-text')).toBeInTheDocument());
    detailPlayback = 'ready';
    act(() => handleEvent({ type: 'asset.changed', data: { asset_ids: [3], aspects: ['playback'] } } as never));
    await waitFor(() => expect(screen.getByTestId('viewer-play')).toBeInTheDocument());
    expect(screen.queryByTestId('playback-notice')).toBeNull();
  });

  it('a link refused as not ready shows the failed state instead of an empty player', async () => {
    render(<Viewer items={[ready()]} startId={3} {...props} />);
    post.mockImplementation(() => fail(404, 'playback_not_ready'));
    await userEvent.click(screen.getByTestId('viewer-play'));
    await waitFor(() => expect(screen.getByTestId('playback-notice-text').textContent).toBe('This video cannot be played in the app'));
    expect(screen.queryByTestId('viewer-video-player')).toBeNull();
  });

  it('an unreachable server is not a failed copy: the usual message shows and Play stays for a retry', async () => {
    const { ApiError } = await import('../api/errors');
    render(<Viewer items={[ready()]} startId={3} {...props} />);
    post.mockImplementation(() => Promise.reject(new ApiError('network', 0, 'x')));
    await userEvent.click(screen.getByTestId('viewer-play'));
    await waitFor(() => expect(useToasts.getState().toasts.some((x) => x.text === 'Cannot reach the server. Check the address and your network.')).toBe(true));
    expect(screen.queryByTestId('playback-notice')).toBeNull();
    expect(screen.queryByTestId('viewer-video-player')).toBeNull();
    // Retry once the server is back.
    post.mockImplementation(() => ok({ url_path: LINK, expires_at: '2030-01-01T00:00:00Z' }, 201));
    await userEvent.click(screen.getByTestId('viewer-play'));
    expect(await screen.findByTestId('viewer-video-player')).toBeInTheDocument();
  });

  it('returning to a video that was played shows the poster with Play; it does not start by itself', async () => {
    render(<Viewer items={[ready(), asset(2)]} startId={3} {...props} />);
    fireEvent.keyDown(window, { key: 'Enter' });
    await screen.findByTestId('viewer-video-player');
    fireEvent.keyDown(window, { key: 'ArrowRight' });
    await waitFor(() => expect(screen.queryByTestId('viewer-video-player')).toBeNull());
    fireEvent.keyDown(window, { key: 'ArrowLeft' });
    expect(await screen.findByTestId('viewer-play')).toBeInTheDocument();
    expect(screen.queryByTestId('viewer-video-player')).toBeNull();
  });

  it('the photo-only controls and their keys are not offered on a video, and are on a photo', () => {
    const { unmount } = render(<Viewer items={[ready(), asset(2)]} startId={3} {...props} />);
    for (const id of ['viewer-fit-group', 'viewer-fit-window', 'viewer-fit-width', 'viewer-fit-height', 'viewer-fit-fill', 'viewer-fit-actual', 'viewer-fit-upscale', 'viewer-refit', 'viewer-zoom-in', 'viewer-zoom-out', 'viewer-zoom-percent', 'viewer-rotate']) {
      expect(screen.queryByTestId(id), id).toBeNull();
    }
    expect(screen.getByTestId('viewer-slideshow')).toBeInTheDocument();
    const prevented = [] as boolean[];
    for (const key of ['w', 'd', 'h', 'c', 'a', 'l', 'u', 'r', '+', '-']) prevented.push(fireEvent.keyDown(window, { key }));
    expect(screen.queryByTestId('viewer-video-player')).toBeNull();
    unmount();
    render(<Viewer items={[asset(2)]} startId={2} {...props} />);
    expect(screen.getByTestId('viewer-fit-group')).toBeInTheDocument();
    expect(screen.getByTestId('viewer-rotate')).toBeInTheDocument();
    expect(screen.getByTestId('viewer-zoom-in')).toBeInTheDocument();
  });

  it('on a video the photo-only keys do not change the fit or the turn', () => {
    render(<Viewer items={[ready(), asset(2)]} startId={3} {...props} />);
    const before = document.body.innerHTML;
    for (const key of ['w', 'd', 'h', 'c', 'a', 'l', 'u', 'r', 'R', '+', '-']) fireEvent.keyDown(window, { key });
    expect(document.body.innerHTML).toBe(before);
  });

  it('an error while playing makes one new link; a second error shows the failed state', async () => {
    render(<Viewer items={[ready()]} startId={3} {...props} />);
    fireEvent.keyDown(window, { key: 'Enter' });
    const el = await screen.findByTestId('viewer-video-player');
    await waitFor(() => expect(el.getAttribute('src')).not.toBeNull());
    fireEvent.error(el);
    await waitFor(() => expect(linkBodies()).toHaveLength(2));
    await waitFor(() => expect(el.getAttribute('src')).not.toBeNull());
    fireEvent.error(el);
    await waitFor(() => expect(screen.getByTestId('playback-notice')).toBeInTheDocument());
  });

  it('a photo has no Play button, and Enter does not ask for a link', () => {
    render(<Viewer items={[asset(2)]} startId={2} {...props} />);
    expect(screen.queryByTestId('viewer-play')).toBeNull();
    expect(screen.getByTestId('viewer-edit')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'Enter' });
    expect(post).not.toHaveBeenCalled();
  });

  it('E on a video says it cannot be edited', () => {
    render(<Viewer items={[ready()]} startId={3} {...props} />);
    fireEvent.keyDown(window, { key: 'e' });
    expect(useToasts.getState().toasts.map((x) => x.text)).toContain('Videos cannot be edited.');
  });

  it('a video whose picture cannot be made says so and still offers Play', async () => {
    render(<Viewer items={[ready({ read_error: 'corrupt_video' })]} startId={3} {...props} />);
    await waitFor(() => expect(screen.getByTestId('viewer-video-note').textContent).toBe("Video, 0:42 · This video's picture cannot be made"));
    expect(screen.getByTestId('viewer-play')).toBeInTheDocument();
    // The note says it once; no second placeholder text under it.
    expect(document.body.textContent?.split("This video's picture cannot be made").length).toBe(2);
    expect(document.querySelector('.stage-ph')).toBeNull();
    // The Play button sits inside the stage, so it follows the picture when the info drawer is open.
    expect(screen.getByTestId('viewer-stage-area').contains(screen.getByTestId('viewer-play'))).toBe(true);
  });
});

describe('playing', () => {
  it('asks the server for a link and hands only the path to the player', async () => {
    post.mockImplementation(() => ok({ url_path: LINK, expires_at: '2030-01-01T00:00:00Z' }, 201));
    start.mockResolvedValue('started');
    const log = vi.spyOn(console, 'log').mockImplementation(() => undefined);
    const err = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    expect(await playVideo(3)).toBe(true);
    expect(start).toHaveBeenCalledWith(LINK);
    // The link is a password: it is never logged.
    for (const spy of [log, err]) expect(JSON.stringify(spy.mock.calls)).not.toContain(TOKEN);
    expect(JSON.stringify(useToasts.getState().toasts)).not.toContain(TOKEN);
  });
  it('opens the player setting when none is set or it is gone', async () => {
    post.mockImplementation(() => ok({ url_path: LINK, expires_at: 'x' }, 201));
    start.mockResolvedValueOnce('no_player');
    expect(await playVideo(3)).toBe(false);
    expect(useUi.getState().settings).toBe('player');
    expect(useToasts.getState().toasts.at(-1)?.text).toBe('No video player is set. Choose one in Settings, Video player.');
    useUi.setState({ settings: null });
    start.mockResolvedValueOnce('player_missing');
    await playVideo(3);
    expect(useToasts.getState().toasts.at(-1)?.text).toBe('The video player was not found. Check Settings, Video player.');
  });
  it('shows the server refusals', async () => {
    post.mockImplementationOnce(() => fail(409, 'not_a_video'));
    await playVideo(2);
    expect(useToasts.getState().toasts.at(-1)?.text).toBe('This is not a video.');
    post.mockImplementationOnce(() => fail(409, 'file_missing'));
    await playVideo(3);
    expect(start).not.toHaveBeenCalled();
    expect(useToasts.getState().toasts).toHaveLength(2);
  });
  it('refuses a link that is not a stream link', async () => {
    post.mockImplementation(() => ok({ url_path: '/api/v1/assets/1/image', expires_at: 'x' }, 201));
    expect(await playVideo(3)).toBe(false);
    expect(start).not.toHaveBeenCalled();
  });
  it('the browser build has a note instead of a program to choose', () => {
    render(<PlayerTab />);
    expect(screen.getByTestId('player-tab').textContent).toBe('In the browser the video opens in a new tab.');
  });
});

describe('messages', () => {
  it('only the admin is told to install the video tools', () => {
    const status = { worker_online: true, worker_last_seen_at: null, library_available: true, unavailable_source_ids: [], library_writable: true, map_available: false, video_tools_available: false, gemini_enabled: false, open_questions: 0 };
    useLive.setState({ connection: 'live', status, jobs: { queued: 0, running: 0, failed: 0 }, scan: null });
    useSession.setState({ user: { id: 1, username: 'a', display_name: 'A', role: 'member', is_active: true } });
    const { unmount } = render(<StatusBar />);
    expect(screen.queryByTestId('video-tools-missing')).toBeNull();
    unmount();
    useSession.setState({ user: { id: 1, username: 'a', display_name: 'A', role: 'admin', is_active: true } });
    render(<StatusBar />);
    expect(screen.getByTestId('video-tools-missing').textContent).toBe('Install ffmpeg on the server to show video pictures');
  });
  it('the info panel gives the length, codecs and turn of a video', () => {
    const detail = {
      ...video(3),
      revision: 1, content_hash: 'h', byte_size: 1000, mime_type: 'video/mp4', camera: {}, taken_source: 'video_tags',
      video: { duration_ms: 42_000, video_codec: 'h264', audio_codec: null, rotation: 90 },
      location: null, location_suggestions: [], files: [], tags: [], faces: [], descriptions: [], relations: [], set_ids: [],
    } as unknown as Parameters<typeof InfoPanel>[0]['asset'];
    render(<InfoPanel asset={detail} tagInput={{ current: null }} onChanged={() => undefined} />);
    expect(screen.getByTestId('info-video').textContent).toBe('Length 0:42, Picture h264, Sound none, turned 90°');
    expect(screen.getByText('from the camera (video file)')).toBeInTheDocument();
  });
});

describe('slideshow and screensaver skip videos', () => {
  it('the player shows photos only', async () => {
    fetched.length = 0;
    vi.useFakeTimers();
    try {
      vi.stubGlobal('matchMedia', () => ({ matches: false, addEventListener: () => undefined, removeEventListener: () => undefined }));
      URL.revokeObjectURL = () => undefined;
      render(<SlidePlayer items={[video(1), asset(2), video(3)]} settings={{ ...defaultSlideshow, loop: true }} controls onExit={() => undefined} />);
      await act(async () => void (await vi.advanceTimersByTimeAsync(50)));
      // Only the photo is ever fetched: the videos are not part of the show.
      expect([...new Set(fetched)]).toEqual([2]);
    } finally {
      vi.useRealTimers();
    }
  });
  it('the screensaver asks for photos only', async () => {
    post.mockImplementation(() => ok({ items: [asset(2)], next_cursor: null, prev_cursor: null }));
    await loadSetPhotos(4);
    expect(post).toHaveBeenCalledTimes(1);
    expect((post.mock.calls[0]![1] as { body: { filter: unknown } }).body.filter).toEqual({ set_id: 4, versions: 'latest', media_kind: 'image' });
  });
});

// ---------------------------------------------------------------- scenarios with the real Library
const LIST = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10];
const VIDEOS = [3, 7];
const BEACH = [2, 3, 5];
type F = { media_kind?: string; tag_ids?: number[]; versions?: string };
type Body = { filter?: F; query?: string; sort?: string; limit?: number };
let sent: { path: string; body: Body }[] = [];

const entry = (id: number) => (VIDEOS.includes(id) ? video(id, id === 3 ? 42_000 : 3_725_000) : asset(id));
const matches = (id: number, f: F = {}) =>
  (f.media_kind !== 'video' || VIDEOS.includes(id)) && (f.media_kind !== 'image' || !VIDEOS.includes(id)) && (!f.tag_ids || f.tag_ids.every(() => BEACH.includes(id)));

function fakeServer(path: string, opts: { body: Body }) {
  sent.push({ path, body: opts.body });
  const ids = LIST.filter((id) => matches(id, opts.body.filter));
  if (path === '/assets/timeline') {
    const v = ids.filter((id) => VIDEOS.includes(id)).length;
    return ok({ buckets: ids.length ? [{ period: '2024-06', count: ids.length, video_count: v, cover_asset_id: ids[0] }] : [], undated_count: 0, undated_video_count: 0 });
  }
  if (path === '/assets/query') return ok({ items: ids.map(entry), next_cursor: null, prev_cursor: null });
  if (path === '/search') {
    const found = LIST.filter((id) => BEACH.includes(id) && matches(id, opts.body.filter));
    return ok({ items: found.map((id) => ({ asset: entry(id) })), semantic_status: 'not_needed', people: [], other_words: opts.body.query ?? '', total: found.length, total_is_minimum: false, weak_count: 0 });
  }
  return ok({ items: [] });
}

const shown = () => screen.queryAllByTestId('grid-cell').map((c) => Number(c.id.replace('cell-', '')));
const countOf = () => screen.getByTestId('library-count').textContent ?? '';
const lists = () => sent.filter((r) => r.path === '/assets/query').map((r) => r.body.filter);
const timelines = () => sent.filter((r) => r.path === '/assets/timeline').map((r) => r.body.filter);
const LATEST = { versions: 'latest' };

describe('video scenarios in the Library', () => {
  beforeEach(() => {
    sent = [];
    post.mockImplementation(fakeServer);
    get.mockImplementation(() => ok({ items: [] }));
    // These scenarios start from Photos + videos (no media kind); the next block starts from the default.
    useBrowse.setState({ filter: { versions: 'latest' }, sort: 'taken_desc', search: '', searchSort: 'taken_desc', includeWeak: false, before: null, picked: [], mode: 'browse', similarTo: null });
    useSelection.setState({ ids: new Set(), cursor: 0, anchor: null });
    useNav.setState({ viewerId: null, pendingScroll: null });
    useSession.setState({ server: 'http://srv.invalid', user: { id: 1, username: 'a', display_name: 'A', role: 'member', is_active: true } });
    useNames.setState({ folders: {}, sets: {} });
  });

  const app = () =>
    render(
      <>
        <Header />
        <FilterBar />
        <Library />
      </>,
    );

  it('both kinds: all 10 shown, the count says 10 items with 2 videos, nothing extra is sent', async () => {
    app();
    await waitFor(() => expect(shown()).toEqual(LIST));
    await waitFor(() => expect(countOf()).toBe('10 items, 2 of them videos'));
    expect(lists()).toEqual([LATEST]);
    expect(timelines()).toEqual([LATEST]);
    expect(screen.getAllByTestId('video-mark')).toHaveLength(2);
    expect(screen.getAllByTestId('video-length').map((x) => x.textContent)).toEqual(['0:42', '1:02:05']);
    expect(screen.queryByTestId('filter-chip-media')).toBeNull();
    expect(screen.getByTestId('media-kind-all').getAttribute('aria-pressed')).toBe('true');
  });

  it('Videos: the filter is sent to the list and the counts, ids 3 and 7, "2 videos", a chip', async () => {
    app();
    await waitFor(() => expect(shown()).toEqual(LIST));
    await userEvent.click(screen.getByTestId('media-kind-video'));
    await waitFor(() => expect(shown()).toEqual(VIDEOS));
    await waitFor(() => expect(countOf()).toBe('2 videos'));
    expect(lists().at(-1)).toEqual({ ...LATEST, media_kind: 'video' });
    expect(timelines().at(-1)).toEqual({ ...LATEST, media_kind: 'video' });
    expect(screen.getByTestId('filter-chip-media').textContent).toContain('Videos only');
  });

  it('Photos: ids without 3 and 7, "8 photos"; Both again sends no media kind', async () => {
    app();
    await waitFor(() => expect(shown()).toEqual(LIST));
    await userEvent.click(screen.getByTestId('media-kind-image'));
    await waitFor(() => expect(shown()).toEqual([1, 2, 4, 5, 6, 8, 9, 10]));
    await waitFor(() => expect(countOf()).toBe('8 photos'));
    expect(lists().at(-1)).toEqual({ ...LATEST, media_kind: 'image' });
    await userEvent.click(screen.getByTestId('media-kind-all'));
    await waitFor(() => expect(shown()).toEqual(LIST));
    expect(lists().at(-1)).toEqual(LATEST);
    expect(timelines().at(-1)).toEqual(LATEST);
  });

  it('a text search lists the video by its tag; with Videos only it lists just that video', async () => {
    app();
    await waitFor(() => expect(shown()).toEqual(LIST));
    const box = screen.getByTestId('search-input') as HTMLInputElement;
    await userEvent.type(box, 'beach{Enter}');
    await waitFor(() => expect(shown()).toEqual(BEACH));
    await waitFor(() => expect(countOf()).toBe('3 items, 1 of them a video'));
    const requests = sent.filter((r) => r.path === '/search' && (r.body.limit ?? 0) > 1).map((r) => r.body);
    expect(requests.at(-1)).toEqual({ query: 'beach', filter: LATEST, limit: 500, sort: 'taken_desc' });
    await act(async () => useBrowse.getState().patchFilter({ media_kind: 'video' }));
    await waitFor(() => expect(shown()).toEqual([3]));
    await waitFor(() => expect(countOf()).toBe('1 video'));
    const last = sent.filter((r) => r.path === '/search' && (r.body.limit ?? 0) > 1).at(-1)!.body;
    expect(last.filter).toEqual({ ...LATEST, media_kind: 'video' });
  });
});

// ---------------------------------------------------------------- the default and the tiles
const IMAGES = [1, 2, 4, 5, 6, 8, 9, 10];
describe('photos only by default, videos as tiles', () => {
  beforeEach(() => {
    sent = [];
    post.mockImplementation((path: string, opts: { body: Body }) => (path === '/assets/{id}/stream-link' ? ok({ url_path: LINK, expires_at: '2030-01-01T00:00:00Z' }, 201) : fakeServer(path, opts)));
    get.mockImplementation(() => ok({ items: [] }));
    start.mockResolvedValue('started');
    useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', searchSort: 'taken_desc', includeWeak: false, before: null, picked: [], mode: 'browse', similarTo: null });
    useSelection.setState({ ids: new Set(), cursor: 0, anchor: null });
    useNav.setState({ viewerId: null, pendingScroll: null });
    useSession.setState({ server: 'http://srv.invalid', user: { id: 1, username: 'a', display_name: 'A', role: 'member', is_active: true } });
    useNames.setState({ folders: {}, sets: {} });
  });
  const app = () =>
    render(
      <>
        <Header />
        <FilterBar />
        <Library />
      </>,
    );
  const cell = (id: number) => document.getElementById(`cell-${id}`) as HTMLElement;
  const IMG = { versions: 'latest', media_kind: 'image' };

  it('starts with photos only: media_kind image is sent to the list and the counts, no video shown', async () => {
    app();
    await waitFor(() => expect(shown()).toEqual(IMAGES));
    await waitFor(() => expect(countOf()).toBe('8 photos'));
    expect(lists()).toEqual([IMG]);
    expect(timelines()).toEqual([IMG]);
    expect(screen.getByTestId('media-kind-image').getAttribute('aria-pressed')).toBe('true');
    expect(screen.queryByTestId('filter-chip-media')).toBeNull();
    expect(screen.queryAllByTestId('video-mark')).toHaveLength(0);
    expect([...screen.getByTestId('media-kind').querySelectorAll('button')].map((b) => b.textContent)).toEqual(['Photos', 'Photos + videos', 'Videos']);
  });

  it('Photos + videos shows the videos among the photos in the same order, as distinct tiles with a play mark and length', async () => {
    app();
    await waitFor(() => expect(shown()).toEqual(IMAGES));
    await userEvent.click(screen.getByTestId('media-kind-all'));
    await waitFor(() => expect(shown()).toEqual(LIST));
    expect(lists().at(-1)).toEqual({ versions: 'latest' });
    expect(cell(3).classList.contains('video')).toBe(true);
    expect(cell(7).classList.contains('video')).toBe(true);
    expect(cell(2).classList.contains('video')).toBe(false);
    expect(cell(3).querySelector('[data-testid="video-play-button"]')).not.toBeNull();
    expect(cell(3).querySelector('[data-testid="video-length"]')?.textContent).toBe('0:42');
    expect(cell(2).querySelector('[data-testid="video-play-button"]')).toBeNull();
  });

  it('a single click selects a video like a photo; Ctrl and Shift select several', async () => {
    useBrowse.setState({ filter: { versions: 'latest' } });
    app();
    await waitFor(() => expect(shown()).toEqual(LIST));
    await userEvent.click(cell(3));
    expect([...useSelection.getState().ids]).toEqual([3]);
    expect(screen.queryByTestId('viewer')).toBeNull();
    fireEvent.click(cell(5), { ctrlKey: true });
    expect([...useSelection.getState().ids].sort()).toEqual([3, 5]);
    fireEvent.click(cell(7), { shiftKey: true });
    expect([...useSelection.getState().ids].sort((a, b) => a - b)).toEqual([3, 5, 6, 7]);
  });

  it('the play mark of a tile opens the viewer and plays in the app (a playback link, not the outside player)', async () => {
    useBrowse.setState({ filter: { versions: 'latest' } });
    app();
    await waitFor(() => expect(shown()).toEqual(LIST));
    await userEvent.click(within(cell(3)).getByTestId('video-play-button'));
    expect(await screen.findByTestId('viewer')).toBeInTheDocument();
    expect(await screen.findByTestId('viewer-video-player')).toBeInTheDocument();
    expect(post).toHaveBeenCalledWith('/assets/{id}/stream-link', { params: { path: { id: 3 } }, body: { kind: 'playback' } });
    expect(start).not.toHaveBeenCalled();
  });

  it('a double-click on a video tile plays it in the outside player and does not open the viewer; a photo opens the viewer', async () => {
    useBrowse.setState({ filter: { versions: 'latest' } });
    app();
    await waitFor(() => expect(shown()).toEqual(LIST));
    await userEvent.dblClick(cell(3));
    await waitFor(() => expect(start).toHaveBeenCalledWith(LINK));
    expect(post).toHaveBeenCalledWith('/assets/{id}/stream-link', { params: { path: { id: 3 } } });
    expect(screen.queryByTestId('viewer')).toBeNull();
    await userEvent.dblClick(cell(2));
    expect(await screen.findByTestId('viewer')).toBeInTheDocument();
    expect(start).toHaveBeenCalledTimes(1);
  });

  it('a saved view keeps its own media kind: Videos, Photos, and none (which means both)', async () => {
    app();
    await waitFor(() => expect(shown()).toEqual(IMAGES));
    act(() => useBrowse.getState().applyView({ versions: 'latest', media_kind: 'video' }, 'taken_desc'));
    await waitFor(() => expect(shown()).toEqual(VIDEOS));
    expect(lists().at(-1)).toEqual({ versions: 'latest', media_kind: 'video' });
    act(() => useBrowse.getState().applyView({ versions: 'latest' }, 'taken_desc'));
    await waitFor(() => expect(shown()).toEqual(LIST));
    expect(lists().at(-1)).toEqual({ versions: 'latest' });
    act(() => useBrowse.getState().applyView({ versions: 'latest', media_kind: 'image' }, 'taken_desc'));
    await waitFor(() => expect(shown()).toEqual(IMAGES));
    expect(lists().at(-1)).toEqual(IMG);
  });

  it('the chosen kind stays when a folder is chosen; a new app start is Photos again', async () => {
    useBrowse.setState({ filter: { versions: 'latest' } });
    act(() => useBrowse.getState().chooseFolder(4));
    expect(useBrowse.getState().filter).toEqual({ versions: 'latest', folder_id: 4, include_subfolders: true });
    act(() => useBrowse.getState().patchFilter({ media_kind: 'video' }));
    act(() => useBrowse.getState().chooseFolder(5));
    expect(useBrowse.getState().filter.media_kind).toBe('video');
    resetBrowse();
    expect(useBrowse.getState().filter).toEqual(IMG);
  });
});

describe('layout rules that jsdom cannot measure', () => {
  // The test setup turns CSS imports off, so the style sheet is read as a plain file.
  let css = '';
  beforeAll(async () => {
    const fs = (await import(/* @vite-ignore */ 'node:fs' as string)) as { readFileSync: (u: string, enc: string) => string };
    css = fs.readFileSync('src/styles.css', 'utf8');
  });
  const rule = (sel: string) => css.split('\n').filter((l: string) => l.startsWith(`${sel} {`)).join(' ');
  it('the media kind group keeps its content size or wraps, and never clips a button', () => {
    const g = rule('.kind-group');
    expect(g).toContain('flex: 0 0 auto');
    expect(g).toContain('flex-wrap: wrap');
    expect(g).toContain('max-inline-size: 100%');
    expect(rule('.kind-group button')).toContain('white-space: nowrap');
  });
  it('a tile keeps the date on one line with an ellipsis, and the length on a dark backdrop at the top', () => {
    const d = rule('.cell-date');
    expect(d).toContain('text-overflow: ellipsis');
    expect(d).toContain('white-space: nowrap');
    expect(rule('.cell-info')).toContain('flex-wrap: nowrap');
    const l = rule('.video-length');
    expect(l).toContain('inset-block-start');
    expect(l).toMatch(/rgba\(0, 0, 0, 0\.[89]/);
  });
});
