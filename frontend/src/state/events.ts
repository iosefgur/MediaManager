import { invoke, Channel } from '@tauri-apps/api/core';
import { create } from 'zustand';

import { api, call, getToken } from '../api/client';
import type { ApiEvent, Job, Scan, Status } from '../api/types';
import { getOrigin, isTauri } from '../api/transport';
import { onScanEnded } from './scanReport';
import { onSourceChanged } from './sources';

export type Connection = 'idle' | 'connecting' | 'live' | 'waiting';

interface LiveState {
  connection: Connection;
  retryInSeconds: number;
  status: Status | null;
  scan: Scan | null;
  moveJob: Job | null;
  jobs: { queued: number; running: number; failed: number };
  /** Bumped after every reconnect and every `resync`: everything on screen should be fetched again. */
  epoch: number;
  /** Last time each photo was reported changed, with the aspects. */
  changed: Record<number, { at: number; aspects: string[] }>;
  setsEpoch: number;
  /** Bumped when a source was added, changed, removed or came back (the admin's list is fetched again). */
  sourcesEpoch: number;
  /** Bumped when a person or their faces changed (also when suggestions arrive). */
  peopleEpoch: number;
  /** Bumped when every group of unnamed faces was replaced. */
  clustersEpoch: number;
  /** Bumped when the suggested names of groups changed; the groups and their IDs are the same. */
  suggestionsEpoch: number;
  /** Bumped only by the `face_clusters.changed` event: every group ID known before is now invalid. */
  groupsReplaced: number;
}

export const useLive = create<LiveState>(() => ({
  connection: 'idle',
  retryInSeconds: 0,
  status: null,
  scan: null,
  moveJob: null,
  jobs: { queued: 0, running: 0, failed: 0 },
  epoch: 0,
  changed: {},
  setsEpoch: 0,
  sourcesEpoch: 0,
  peopleEpoch: 0,
  clustersEpoch: 0,
  suggestionsEpoch: 0,
  groupsReplaced: 0,
}));

type Listener = (ids: number[], aspects: string[]) => void;
const assetListeners = new Set<Listener>();
/** Called with the ids of changed photos (up to 200 per event). */
export function onAssetsChanged(listener: Listener): () => void {
  assetListeners.add(listener);
  return () => assetListeners.delete(listener);
}

export const BACKOFF_SECONDS = [1, 2, 4, 8, 16, 30];
export function backoffSeconds(attempt: number): number {
  return BACKOFF_SECONDS[Math.min(attempt, BACKOFF_SECONDS.length - 1)] ?? 30;
}

/** Apply one message from the server. Unknown types are ignored. */
export function handleEvent(event: ApiEvent): void {
  const data = event.data as unknown;
  switch (event.type) {
    case 'ready':
    case 'status.changed':
      useLive.setState({ status: data as Status });
      break;
    case 'resync':
      // reason `source`: photos of a source were hidden or shown; the epoch refetches lists, counts and the folder tree.
      useLive.setState((s) => ({ epoch: s.epoch + 1, sourcesEpoch: s.sourcesEpoch + 1, setsEpoch: s.setsEpoch + 1, peopleEpoch: s.peopleEpoch + 1, clustersEpoch: s.clustersEpoch + 1 }));
      void refreshJobs();
      break;
    case 'source.changed': {
      const d = data as { source_id: number; change: string };
      useLive.setState((s) => ({ epoch: s.epoch + 1, sourcesEpoch: s.sourcesEpoch + 1 }));
      onSourceChanged(d.source_id, d.change);
      break;
    }
    case 'asset.changed': {
      const d = data as { asset_ids: number[]; aspects: string[] };
      const now = Date.now();
      useLive.setState((s) => {
        const changed = { ...s.changed };
        for (const id of d.asset_ids) changed[id] = { at: now, aspects: d.aspects };
        return { changed };
      });
      assetListeners.forEach((l) => l(d.asset_ids, d.aspects));
      break;
    }
    case 'set.changed':
      useLive.setState((s) => ({ setsEpoch: s.setsEpoch + 1 }));
      break;
    case 'person.changed':
      useLive.setState((s) => ({ peopleEpoch: s.peopleEpoch + 1 }));
      break;
    case 'face_cluster_suggestions.changed':
      useLive.setState((s) => ({ suggestionsEpoch: s.suggestionsEpoch + 1 }));
      break;
    case 'face_clusters.changed':
      useLive.setState((s) => ({ clustersEpoch: s.clustersEpoch + 1, peopleEpoch: s.peopleEpoch + 1, groupsReplaced: s.groupsReplaced + 1 }));
      break;
    case 'scan.changed':
      useLive.setState({ scan: data as Scan });
      if ((data as Scan).status !== 'running') onScanEnded(data as Scan);
      break;
    case 'job.changed':
      useLive.setState({ moveJob: data as Job });
      break;
    default:
      break;
  }
}

export async function refreshStatus(): Promise<void> {
  try {
    useLive.setState({ status: await call(api.GET('/status')) });
  } catch {
    // The next event or poll will try again.
  }
}

export async function refreshJobs(): Promise<void> {
  try {
    const { items } = await call(api.GET('/jobs/summary'));
    const sum = (k: 'queued' | 'running' | 'failed') => items.reduce((n, i) => n + i[k], 0);
    useLive.setState({ jobs: { queued: sum('queued'), running: sum('running'), failed: sum('failed') } });
  } catch {
    // Not critical.
  }
}

// ---- connection -------------------------------------------------------------------------
let running = false;
let attempt = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
let ticker: ReturnType<typeof setInterval> | undefined;
let poller: ReturnType<typeof setInterval> | undefined;
let closeSocket: (() => void) | null = null;
let onAuthLost: (() => void) | null = null;

export function setAuthLostHandler(handler: () => void): void {
  onAuthLost = handler;
}

interface Socket {
  send(text: string): void;
  close(): void;
}

type SocketHandlers = {
  open(): void;
  text(text: string): void;
  closed(code: number): void;
};

function openSocket(handlers: SocketHandlers): Socket {
  if (isTauri()) {
    const channel = new Channel<{ kind: 'open' } | { kind: 'text'; text: string } | { kind: 'closed'; code: number }>();
    channel.onmessage = (m) => {
      if (m.kind === 'open') handlers.open();
      else if (m.kind === 'text') handlers.text(m.text);
      else handlers.closed(m.code);
    };
    void invoke('ws_connect', { onEvent: channel }).catch(() => handlers.closed(1006));
    return {
      send: (text) => void invoke('ws_send', { text }),
      close: () => void invoke('ws_close'),
    };
  }
  const url = new URL(getOrigin());
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  url.pathname = '/api/v1/events';
  const ws = new WebSocket(url);
  ws.onopen = () => handlers.open();
  ws.onmessage = (e) => typeof e.data === 'string' && handlers.text(e.data);
  ws.onclose = (e) => handlers.closed(e.code);
  return { send: (text) => ws.send(text), close: () => ws.close() };
}

function scheduleReconnect(): void {
  if (!running) return;
  const seconds = backoffSeconds(attempt++);
  useLive.setState({ connection: 'waiting', retryInSeconds: seconds });
  clearInterval(ticker);
  ticker = setInterval(() => {
    useLive.setState((s) => ({ retryInSeconds: Math.max(0, s.retryInSeconds - 1) }));
  }, 1000);
  timer = setTimeout(connect, seconds * 1000);
}

function connect(): void {
  if (!running) return;
  clearInterval(ticker);
  useLive.setState({ connection: 'connecting' });
  const socket = openSocket({
    open() {
      const token = getToken();
      if (token) socket.send(JSON.stringify({ type: 'auth', token }));
    },
    text(text) {
      let event: ApiEvent;
      try {
        event = JSON.parse(text) as ApiEvent;
      } catch {
        return;
      }
      if (event.type === 'ready') {
        attempt = 0;
        useLive.setState((s) => ({ connection: 'live', epoch: s.epoch + 1, setsEpoch: s.setsEpoch + 1, peopleEpoch: s.peopleEpoch + 1, clustersEpoch: s.clustersEpoch + 1 }));
        void refreshJobs();
      }
      handleEvent(event);
    },
    closed(code) {
      closeSocket = null;
      if (!running) return;
      if (code === 4401) {
        stopEvents();
        onAuthLost?.();
        return;
      }
      scheduleReconnect();
      void refreshStatus();
    },
  });
  closeSocket = () => socket.close();
}

export function startEvents(): void {
  if (running) return;
  running = true;
  attempt = 0;
  void refreshStatus();
  void refreshJobs();
  connect();
  // Counts of queued work are not sent as events, so look every 15 seconds while the window is shown.
  poller = setInterval(() => {
    if (!document.hidden) void refreshJobs();
  }, 15000);
}

export function stopEvents(): void {
  running = false;
  clearTimeout(timer);
  clearInterval(ticker);
  clearInterval(poller);
  closeSocket?.();
  closeSocket = null;
  useLive.setState({ connection: 'idle', status: null, scan: null, changed: {} });
}
