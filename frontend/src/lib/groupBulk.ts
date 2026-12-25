import { ApiError } from '../api/errors';
import { t } from '../i18n/strings';

/** What a person saw when they ticked a group: the run sends exactly this person, never a newer suggestion. */
export interface GroupPick {
  /** The suggested person seen when ticked; null for a group without a suggested name (only "Unknown people" takes it). */
  personId: number | null;
  personName: string;
  faceCount: number;
}

/** A group as the list shows it (only what selection needs). */
export interface PickableGroup {
  id: number;
  face_count: number;
  suggestion?: { person_id: number; person_name: string; score?: number } | null;
}

export type Selection = ReadonlyMap<number, GroupPick>;

export function pickOf(g: PickableGroup): GroupPick {
  return g.suggestion ? { personId: g.suggestion.person_id, personName: g.suggestion.person_name, faceCount: g.face_count } : { personId: null, personName: '', faceCount: g.face_count };
}

/** The picks that have a suggested name (the ones "Accept" and "Not these people" act on). */
export function namedPicks<T extends GroupPick>(items: readonly T[]): (T & { personId: number })[] {
  return items.filter((i): i is T & { personId: number } => i.personId !== null);
}

/** The groups between two groups of the list (both ends included), in list order. */
export function pickRange(items: readonly PickableGroup[], fromId: number, toId: number): PickableGroup[] {
  const a = items.findIndex((g) => g.id === fromId);
  const b = items.findIndex((g) => g.id === toId);
  if (b < 0) return [];
  const [lo, hi] = a < 0 ? [b, b] : [Math.min(a, b), Math.max(a, b)];
  return items.slice(lo, hi + 1);
}

/** A suggested name counts as a strong match from this score on ("Accept strong matches"). */
export const STRONG_MATCH_SCORE = 0.75;

/** The leading suggested groups whose score reaches `min`. */
export function strongMatches(items: readonly PickableGroup[], min: number = STRONG_MATCH_SCORE): PickableGroup[] {
  return leadingSuggested(items).filter((g) => (g.suggestion?.score ?? 0) >= min);
}

/** The groups with a suggestion at the top of the list: the first group without one ends it. */
export function leadingSuggested(items: readonly PickableGroup[]): PickableGroup[] {
  const end = items.findIndex((g) => !g.suggestion);
  return (end < 0 ? items : items.slice(0, end)).filter((g) => g.suggestion);
}

export interface PersonSummary {
  personId: number;
  name: string;
  groups: number;
  faces: number;
}

/** One line per person, the person with most faces first, and the totals. */
export function summarize(selection: Selection): { people: PersonSummary[]; groups: number; faces: number; unnamed: number } {
  const byPerson = new Map<number, PersonSummary>();
  let faces = 0;
  let unnamed = 0;
  for (const pick of selection.values()) {
    if (pick.personId === null) {
      unnamed += 1;
      faces += pick.faceCount;
      continue;
    }
    const row = byPerson.get(pick.personId) ?? { personId: pick.personId, name: pick.personName, groups: 0, faces: 0 };
    row.groups += 1;
    row.faces += pick.faceCount;
    byPerson.set(pick.personId, row);
    faces += pick.faceCount;
  }
  const people = [...byPerson.values()].sort((x, y) => y.faces - x.faces || x.name.localeCompare(y.name));
  return { people, groups: selection.size, faces, unnamed };
}

/**
 * Keep only the selected groups whose suggestion is still the one that was seen. Returns the new
 * selection and the IDs dropped. A group missing from a list that has more pages is kept: it may
 * simply be further down, and the run checks it again before sending.
 */
export function reconcile(selection: Selection, items: readonly PickableGroup[], allLoaded: boolean): { selection: Map<number, GroupPick>; dropped: number[] } {
  const byId = new Map(items.map((g) => [g.id, g]));
  const next = new Map<number, GroupPick>();
  const dropped: number[] = [];
  for (const [id, pick] of selection) {
    const g = byId.get(id);
    // A group ticked without a name stays ticked when a name arrives: only "Unknown people" takes it.
    const keep = g ? pick.personId === null || g.suggestion?.person_id === pick.personId : !allLoaded;
    if (keep) next.set(id, pick);
    else dropped.push(id);
  }
  return { selection: next, dropped };
}

export interface BulkItem extends GroupPick {
  id: number;
}

export type StopReason = 'user' | 'offline' | 'busy' | 'signed_out' | 'replaced' | 'errors';

export interface BulkResult {
  /** Groups the server answered for. */
  done: number[];
  /** Groups the server no longer has (404). */
  gone: number[];
  /** Not sent: the suggestion is not the one that was seen. */
  changed: number[];
  /** Sent and failed: these stay selected. */
  failed: number[];
  /** Not reached because the run stopped. */
  notRun: number[];
  faces: number;
  skippedFaces: number;
  stopped: StopReason | null;
}

export interface BulkDeps {
  action: 'confirm' | 'reject' | 'ignore';
  /** Sends one decision; resolves null when the group is gone (404). */
  send: (item: BulkItem) => Promise<{ changed: number; skipped: number } | null>;
  /** The person now suggested for a group: null for none, undefined when the group is not in the list. */
  suggestedNow: (id: number) => number | null | undefined;
  /** All group IDs became invalid (`face_clusters.changed`). */
  replaced: () => boolean;
  stopRequested: () => boolean;
  onProgress: (sent: number, total: number) => void;
  /** Waits before the one retry after a 503 (default: a second). */
  pause?: (ms: number) => Promise<void>;
}

/** Pause before the one retry after "server busy". */
export const BUSY_RETRY_MS = 1000;

const STOP_TEXT = {
  user: 'groupsStoppedUser',
  offline: 'groupsStoppedOffline',
  busy: 'groupsStoppedBusy',
  signed_out: 'groupsStoppedSignedOut',
  replaced: 'groupsStoppedReplaced',
  errors: 'groupsStoppedErrors',
} as const;

export const groupsText = (n: number): string => (n === 1 ? t('groupsOne') : t('groupsMany', { count: n }));
export const facesText = (n: number): string => (n === 1 ? t('facesOne') : t('facesMany', { count: n }));

/** The one message at the end of a run. `left`: the panel was left, so no selection is kept. */
export function bulkResultText(action: 'confirm' | 'reject' | 'ignore', r: BulkResult, left = false): string {
  const keeps = !left && r.stopped !== 'replaced';
  const parts: string[] = [];
  if (action === 'confirm') parts.push(t('groupsResultNamed', { groups: groupsText(r.done.length), faces: facesText(r.faces) }));
  else if (action === 'ignore') parts.push(t('groupsResultUnknown', { groups: groupsText(r.done.length), faces: facesText(r.faces) }));
  else parts.push(t('groupsResultRejected', { groups: groupsText(r.done.length) }));
  if (r.skippedFaces > 0) parts.push(t('groupsResultSkippedFaces', { faces: facesText(r.skippedFaces) }));
  if (r.failed.length > 0) parts.push(t(keeps ? 'groupsResultFailed' : 'groupsResultFailedGone', { groups: groupsText(r.failed.length) }));
  if (r.changed.length > 0) parts.push(t('groupsResultChanged', { groups: groupsText(r.changed.length) }));
  if (r.gone.length > 0) parts.push(t('groupsResultGone', { groups: groupsText(r.gone.length) }));
  if (r.stopped) {
    parts.push(t(left && r.stopped === 'user' ? 'groupsStoppedLeft' : STOP_TEXT[r.stopped]));
    if (r.notRun.length > 0) parts.push(t(keeps ? 'groupsResultNotRun' : 'groupsResultNotRunGone', { groups: groupsText(r.notRun.length) }));
  }
  return parts.join(' ');
}

/** Failures in a row after which a run stops: something is wrong that more requests will not fix. */
export const MAX_FAILURES_IN_A_ROW = 5;

const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));
const isBusy = (e: unknown) => e instanceof ApiError && e.status === 503;

/**
 * Send the decisions one at a time, in the order given. Nothing about the list can reorder the run:
 * the items are a snapshot. Before each one, the group's suggestion is compared with what was seen.
 * A 503 is tried once more after a pause (a decision on undecided faces can be repeated safely).
 */
export async function runBulk(items: readonly BulkItem[], deps: BulkDeps): Promise<BulkResult> {
  const r: BulkResult = { done: [], gone: [], changed: [], failed: [], notRun: [], faces: 0, skippedFaces: 0, stopped: null };
  const pause = deps.pause ?? wait;
  let inARow = 0;
  let handled = 0;
  deps.onProgress(0, items.length);
  for (let i = 0; i < items.length; i++) {
    const item = items[i]!;
    if (!r.stopped) {
      if (deps.stopRequested()) r.stopped = 'user';
      else if (deps.replaced()) r.stopped = 'replaced';
    }
    if (r.stopped) {
      r.notRun.push(item.id);
      continue;
    }
    if (deps.action !== 'ignore' && deps.suggestedNow(item.id) !== item.personId) {
      r.changed.push(item.id);
      deps.onProgress(++handled, items.length);
      continue;
    }
    try {
      let result;
      try {
        result = await deps.send(item);
      } catch (e) {
        if (!isBusy(e)) throw e;
        await pause(BUSY_RETRY_MS);
        result = await deps.send(item);
      }
      inARow = 0;
      if (result === null) r.gone.push(item.id);
      else {
        r.done.push(item.id);
        r.faces += result.changed;
        r.skippedFaces += result.skipped;
      }
    } catch (e) {
      if (e instanceof ApiError && e.code === 'network') r.stopped = 'offline';
      else if (e instanceof ApiError && (e.status === 502 || e.status === 503 || e.status === 504)) r.stopped = 'busy';
      else if (e instanceof ApiError && e.status === 401) r.stopped = 'signed_out';
      else {
        r.failed.push(item.id);
        if (++inARow >= MAX_FAILURES_IN_A_ROW) r.stopped = 'errors';
      }
      // A group lost to a stop was not tried again; it stays selected like a failed one.
      if (r.stopped === 'offline' || r.stopped === 'busy' || r.stopped === 'signed_out') r.notRun.push(item.id);
    }
    deps.onProgress(++handled, items.length);
  }
  return r;
}
