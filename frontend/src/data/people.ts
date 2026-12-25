import { useEffect, useState } from 'react';

import { api, call } from '../api/client';
import { isAbort } from '../api/errors';
import type { Face } from '../api/types';

const CAP = 2000;
const cache = new Map<string, string>();

/** Face crops go a few at a time, so they never crowd out the photo thumbnails. A request that is
 * still waiting when its view goes away is dropped from the queue; a running one is aborted. */
const MAX_RUNNING = 8;
let running = 0;
const waiting: Array<() => void> = [];
function pump(): void {
  while (running < MAX_RUNNING && waiting.length > 0) waiting.shift()!();
}
function queued(start: () => Promise<void>): () => void {
  let state: 'waiting' | 'running' | 'done' = 'waiting';
  const go = () => {
    state = 'running';
    running += 1;
    void start().finally(() => {
      state = 'done';
      running -= 1;
      pump();
    });
  };
  waiting.push(go);
  pump();
  return () => {
    if (state !== 'waiting') return;
    const at = waiting.indexOf(go);
    if (at >= 0) waiting.splice(at, 1);
    state = 'done';
  };
}

/** The crop of a face, as an object URL. Cached, and the request is cancelled when the face leaves the screen. */
export function useFaceImage(faceId: number, revision: number): { url: string | null; failed: boolean } {
  const key = `${faceId}:${revision}`;
  const [state, setState] = useState<{ key: string; url: string | null; failed: boolean }>({ key, url: cache.get(key) ?? null, failed: false });
  useEffect(() => {
    const hit = cache.get(key);
    if (hit) {
      // Already known (also after an aborted request): no new request, and no extra render when the state shows it.
      setState((prev) => (prev.key === key && prev.url === hit && !prev.failed ? prev : { key, url: hit, failed: false }));
      return;
    }
    setState((prev) => (prev.key === key && prev.url === null && !prev.failed ? prev : { key, url: null, failed: false }));
    const controller = new AbortController();
    const dequeue = queued(() =>
      call(api.GET('/faces/{id}/image', { params: { path: { id: faceId } }, parseAs: 'blob', signal: controller.signal }))
        .then((blob) => {
          const url = URL.createObjectURL(blob as unknown as Blob);
          cache.set(key, url);
          if (cache.size > CAP) {
            const oldest = cache.keys().next().value as string;
            URL.revokeObjectURL(cache.get(oldest)!);
            cache.delete(oldest);
          }
          setState({ key, url, failed: false });
        })
        .catch((e) => {
          if (!isAbort(e)) setState({ key, url: null, failed: true });
        }),
    );
    return () => {
      dequeue();
      controller.abort();
    };
  }, [key, faceId]);
  return state.key === key ? state : { url: null, failed: false };
}

export type FaceAction = 'confirm' | 'reject' | 'ignore' | 'not_a_face' | 'clear';

export interface DecideOutcome {
  applied: number;
  conflicts: number;
  merged: number;
  missing: number;
}

/** One request of decisions, each face with its own person and the revision that was seen. At most 500. */
export async function decideSuggested(
  picks: readonly { faceId: number; revision: number; personId: number }[],
  action: 'confirm' | 'reject',
): Promise<{ face_id: number; result: 'applied' | 'revision_conflict' | 'not_found' | 'person_merged' }[]> {
  const { results } = await call(
    api.POST('/faces/decisions', { body: { decisions: picks.map((p) => ({ face_id: p.faceId, revision: p.revision, action, person_id: p.personId })) } }),
  );
  return results;
}

/** Send decisions for faces, each with the revision we saw. */
export async function decideFaces(faces: Pick<Face, 'id' | 'revision'>[], action: FaceAction, personId?: number): Promise<DecideOutcome> {
  const out: DecideOutcome = { applied: 0, conflicts: 0, merged: 0, missing: 0 };
  for (let i = 0; i < faces.length; i += 500) {
    const chunk = faces.slice(i, i + 500);
    const { results } = await call(
      api.POST('/faces/decisions', {
        body: { decisions: chunk.map((f) => ({ face_id: f.id, revision: f.revision, action, ...(personId !== undefined ? { person_id: personId } : {}) })) },
      }),
    );
    for (const r of results) {
      if (r.result === 'applied') out.applied++;
      else if (r.result === 'revision_conflict') out.conflicts++;
      else if (r.result === 'person_merged') out.merged++;
      else out.missing++;
    }
  }
  return out;
}

/** One request of decisions for faces that are only identified by id and revision (at most 500). One answer per face. */
export async function decideFacePicks(
  picks: readonly { faceId: number; revision: number }[],
  action: 'clear' | 'confirm' | 'ignore',
  personId?: number,
): Promise<{ face_id: number; result: 'applied' | 'revision_conflict' | 'not_found' | 'person_merged' }[]> {
  const { results } = await call(
    api.POST('/faces/decisions', {
      body: { decisions: picks.map((p) => ({ face_id: p.faceId, revision: p.revision, action, ...(personId !== undefined ? { person_id: personId } : {}) })) },
    }),
  );
  return results;
}
