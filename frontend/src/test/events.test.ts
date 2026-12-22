import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { ApiEvent, Status } from '../api/types';
import { backoffSeconds, handleEvent, onAssetsChanged, useLive } from '../state/events';

const status = (online: boolean): Status => ({
  worker_online: online,
  worker_last_seen_at: null,
  library_available: true, unavailable_source_ids: [],
  library_writable: false,
  map_available: false,
  video_tools_available: true,
  gemini_enabled: false,
  open_questions: 0,
});
const ev = (type: string, data: unknown): ApiEvent => ({ type, at: '2026-01-01T00:00:00Z', data } as unknown as ApiEvent);

describe('events', () => {
  beforeEach(() => useLive.setState({ epoch: 0, status: null, changed: {}, scan: null }));

  it('backs off 1, 2, 4 ... 30 seconds', () => {
    expect([0, 1, 2, 3, 4, 5, 6, 20].map(backoffSeconds)).toEqual([1, 2, 4, 8, 16, 30, 30, 30]);
  });

  it('takes status from ready and status.changed', () => {
    handleEvent(ev('ready', status(false)));
    expect(useLive.getState().status?.worker_online).toBe(false);
    handleEvent(ev('status.changed', status(true)));
    expect(useLive.getState().status?.worker_online).toBe(true);
  });

  it('bumps the epoch on resync so screens fetch again', () => {
    handleEvent(ev('resync', { reason: 'bulk_change' }));
    expect(useLive.getState().epoch).toBe(1);
  });

  it('tells listeners which photos changed and remembers it', () => {
    const seen = vi.fn();
    const off = onAssetsChanged(seen);
    handleEvent(ev('asset.changed', { asset_ids: [3, 4], aspects: ['previews'] }));
    off();
    expect(seen).toHaveBeenCalledWith([3, 4], ['previews']);
    expect(useLive.getState().changed[3]?.aspects).toEqual(['previews']);
  });

  it('ignores event types it does not know', () => {
    expect(() => handleEvent(ev('something.new', {}))).not.toThrow();
    expect(useLive.getState().epoch).toBe(0);
  });

  it('keeps scan progress', () => {
    handleEvent(ev('scan.changed', { id: 1, status: 'running', files_seen: 10 }));
    expect(useLive.getState().scan?.files_seen).toBe(10);
  });
});
