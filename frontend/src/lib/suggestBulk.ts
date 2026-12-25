import { ApiError } from '../api/errors';
import type { Face } from '../api/types';
import { t } from '../i18n/strings';
import { facesText, STRONG_MATCH_SCORE } from './groupBulk';

/** What a person saw when they ticked a suggested face: the run sends exactly this person and revision. */
export interface FacePick {
  faceId: number;
  revision: number;
  personId: number;
  personName: string;
  score: number | null;
}

export type FaceSelection = ReadonlyMap<number, FacePick>;

/** The most decisions the server takes in one request. */
export const DECISION_CHUNK = 500;

/** The suggestion of a face, or null when it has none (a confirmed or undecided face cannot be ticked). */
export function pickOfFace(f: Face): FacePick | null {
  if (f.person_status !== 'suggested' || f.person_id === null) return null;
  return { faceId: f.id, revision: f.revision, personId: f.person_id, personName: f.person_name ?? '', score: f.match_score };
}

/** The suggested faces between two faces of the list (both ends included), in list order. */
export function pickFaceRange(faces: readonly Face[], fromId: number, toId: number): FacePick[] {
  const a = faces.findIndex((f) => f.id === fromId);
  const b = faces.findIndex((f) => f.id === toId);
  if (b < 0) return [];
  const [lo, hi] = a < 0 ? [b, b] : [Math.min(a, b), Math.max(a, b)];
  return faces.slice(lo, hi + 1).flatMap((f) => pickOfFace(f) ?? []);
}

/** Faces whose suggestion scores at least `min` (exactly the minimum counts). A face without a score never does. */
export function strongFaces(faces: readonly Face[], min: number = STRONG_MATCH_SCORE): FacePick[] {
  return faces.flatMap((f) => {
    const p = pickOfFace(f);
    return p && p.score !== null && p.score >= min ? [p] : [];
  });
}

export interface PersonFaces {
  personId: number;
  name: string;
  faces: number;
}

/** One line per person, the person with most faces first, and the total. */
export function summarizeFaces(selection: FaceSelection): { people: PersonFaces[]; faces: number } {
  const by = new Map<number, PersonFaces>();
  for (const p of selection.values()) {
    const row = by.get(p.personId) ?? { personId: p.personId, name: p.personName, faces: 0 };
    row.faces += 1;
    by.set(p.personId, row);
  }
  return { people: [...by.values()].sort((x, y) => y.faces - x.faces || x.name.localeCompare(y.name)), faces: selection.size };
}

export type FaceOutcome = 'applied' | 'revision_conflict' | 'not_found' | 'person_merged';
export type FaceStop = 'user' | 'offline' | 'busy' | 'signed_out' | 'errors';

export interface FaceBulkResult {
  applied: number;
  /** The face changed since it was seen (revision conflict). */
  stale: number;
  merged: number;
  missing: number;
  /** Faces the server answered for, whatever the answer: they leave the selection. */
  settled: number[];
  /** Faces not sent because the run stopped, or whose chunk failed: they stay selected. */
  notRun: number[];
  stopped: FaceStop | null;
}

export interface FaceBulkDeps<P extends { faceId: number } = FacePick> {
  /** Sends one chunk (at most `DECISION_CHUNK`); one answer per face, in order. */
  send: (chunk: readonly P[]) => Promise<{ face_id: number; result: FaceOutcome }[]>;
  stopRequested: () => boolean;
  onProgress: (sent: number, total: number) => void;
}

/** Send the picks in chunks of 500, in the order given. A chunk that fails stops the run; its faces stay selected. */
export async function runFaceBulk<P extends { faceId: number } = FacePick>(picks: readonly P[], deps: FaceBulkDeps<P>): Promise<FaceBulkResult> {
  const r: FaceBulkResult = { applied: 0, stale: 0, merged: 0, missing: 0, settled: [], notRun: [], stopped: null };
  deps.onProgress(0, picks.length);
  for (let i = 0; i < picks.length; i += DECISION_CHUNK) {
    const chunk = picks.slice(i, i + DECISION_CHUNK);
    if (!r.stopped && deps.stopRequested()) r.stopped = 'user';
    if (r.stopped) {
      r.notRun.push(...chunk.map((p) => p.faceId));
      continue;
    }
    try {
      const results = await deps.send(chunk);
      const answered = new Set<number>();
      for (const x of results) {
        answered.add(x.face_id);
        r.settled.push(x.face_id);
        if (x.result === 'applied') r.applied++;
        else if (x.result === 'revision_conflict') r.stale++;
        else if (x.result === 'person_merged') r.merged++;
        else r.missing++;
      }
      r.notRun.push(...chunk.filter((p) => !answered.has(p.faceId)).map((p) => p.faceId));
    } catch (e) {
      if (e instanceof ApiError && e.code === 'network') r.stopped = 'offline';
      else if (e instanceof ApiError && (e.status === 502 || e.status === 503 || e.status === 504)) r.stopped = 'busy';
      else if (e instanceof ApiError && e.status === 401) r.stopped = 'signed_out';
      else r.stopped = 'errors';
      r.notRun.push(...chunk.map((p) => p.faceId));
    }
    deps.onProgress(Math.min(i + chunk.length, picks.length), picks.length);
  }
  return r;
}

const STOP_TEXT = {
  user: 'groupsStoppedUser',
  offline: 'groupsStoppedOffline',
  busy: 'groupsStoppedBusy',
  signed_out: 'groupsStoppedSignedOut',
  errors: 'groupsStoppedErrors',
} as const;

/** The one message at the end of a run. */
export function faceBulkText(action: 'confirm' | 'reject', r: FaceBulkResult): string {
  const parts: string[] = [];
  parts.push(action === 'confirm' ? t('sugResultAccepted', { faces: facesText(r.applied) }) : t('sugResultRejected', { faces: facesText(r.applied) }));
  if (r.stale > 0) parts.push(t('sugResultStale', { faces: facesText(r.stale) }));
  if (r.merged > 0) parts.push(t('sugResultMerged', { faces: facesText(r.merged) }));
  if (r.missing > 0) parts.push(t('sugResultMissing', { faces: facesText(r.missing) }));
  if (r.stopped) parts.push(t(STOP_TEXT[r.stopped]));
  if (r.notRun.length > 0) parts.push(t('sugResultNotRun', { faces: facesText(r.notRun.length) }));
  return parts.join(' ');
}
