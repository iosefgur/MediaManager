import { observeElementRect, useVirtualizer } from '@tanstack/react-virtual';
import { createContext, memo, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';

import { api, call } from '../api/client';
import { ApiError, errorMessage, isAbort } from '../api/errors';
import type { Face, Person } from '../api/types';
/** One group of unnamed faces, as `listFaceClusters` returns it. */
interface FaceCluster {
  id: number;
  face_count: number;
  /** Photos listed for the group (can be 0 when the files are all missing). */
  photo_count: number;
  sample_face_ids: number[];
  /** The person the group looks most like; nobody is named until a person says yes. */
  suggestion?: { person_id: number; person_name: string; score: number } | null;
}
import { useAutoRetry } from '../data/autoRetry';
import { decideFaces } from '../data/people';
import { personNames } from '../data/personNames';
import { useRemote } from '../data/useRemote';
import { personCountParts, personCountsText } from '../lib/personCounts';
import { t } from '../i18n/strings';
import { bulkResultText, facesText, groupsText, leadingSuggested, pickOf, strongMatches, pickRange, reconcile, runBulk, summarize, type BulkItem, type BulkResult, type GroupPick } from '../lib/groupBulk';
import { focusIndexAfter, pickAnchor, rowInView, scrollTargetAfterChange } from '../lib/listAnchor';
import { iso } from '../lib/peopleText';
import { groupRowHeight, LIST_FACE, PAGE_FACE, sampleCount, shownFaceSize, wheelSize } from '../lib/faceSize';
import { useFaceSize } from '../state/faceSize';
import { byAppearances } from '../lib/peopleSort';
import { canMergePeople } from '../lib/permissions';
import { useBrowse } from '../state/browse';
import { useLive } from '../state/events';
import { showMenu, type MenuItem, menuKey } from '../state/contextMenu';
import { beginDecision, endDecision } from '../state/faceGroups';
import { useFaceFocus, useReveal, type RevealScope } from '../state/listNav';
import { useNav } from '../state/nav';
import { useUi } from '../state/ui';
import { useSelection } from '../state/selection';
import { useSession } from '../state/session';
import { toast, toastError } from '../state/toast';
import { Dialog } from './Dialog';
import { formatMoment } from '../lib/video';
import { FaceThumb, LazyFaceThumb, NameDialog, PersonPicker } from './FaceParts';
import { SuggestBar, SuggestBulkCtx, SuggestTick, useSuggestBulk } from './SuggestBulk';
import { UnknownBar, UnknownBulkCtx, UnknownTick, useUnknownBulk } from './UnknownBulk';

/** The filter `person_ids` takes at most this many people. */
const MAX_TOGETHER = 20;

type View = 'people' | 'groups' | 'suggestions';
const VIEWS: View[] = ['people', 'groups', 'suggestions'];
const VIEW_LABEL = { people: 'peopleNamed', groups: 'peopleGroups', suggestions: 'peopleSuggestions' } as const;

interface FaceQuery {
  person_id?: number;
  cluster_id?: number;
  status?: Face['person_status'];
  ungrouped?: boolean;
  /** Faces nobody has decided, with or without a suggested name (the faces of a group). */
  undecided?: boolean;
}

/** One count of a person as a link that lists those photos or videos. Only its text is clickable. */
function CountLink({ text, label, testId, go, disabled = false }: { text: string; label: string; testId: string; go: () => void; disabled?: boolean }) {
  const run = () => {
    if (!disabled) go();
  };
  return (
    <span
      role="link"
      tabIndex={0}
      className="probable-link count-link"
      data-testid={testId}
      aria-label={label}
      onClick={(e) => {
        e.stopPropagation();
        run();
      }}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          e.stopPropagation();
          run();
        }
      }}
    >
      {text}
    </span>
  );
}

/** "N photos, N videos, N probable videos", each part a link: photos only, confirmed videos only, guessed videos. */
function PersonCountLinks({ person, disabled = false }: { person: Person; disabled?: boolean }) {
  const c = personCountParts(person);
  const parts: React.ReactElement[] = [];
  parts.push(
    (person.photo_count ?? 0) > 0 ? (
      <CountLink key="p" text={c.photos} label={t('peopleShowPhotosOf', { name: person.name })} testId="person-photos-link" disabled={disabled} go={() => useBrowse.getState().showPersonKind(person.id, 'image')} />
    ) : (
      <span key="p">{c.photos}</span>
    ),
  );
  if (c.videos) parts.push(<CountLink key="v" text={c.videos} label={t('peopleShowVideosOf', { name: person.name })} testId="person-videos-link" disabled={disabled} go={() => useBrowse.getState().showPersonKind(person.id, 'video')} />);
  if (c.probable) parts.push(<CountLink key="g" text={c.probable} label={t('peopleShowProbable', { name: person.name })} testId="person-probable-link" disabled={disabled} go={() => useBrowse.getState().showPersonGuesses(person.id)} />);
  return (
    <>
      {parts.map((p, i) => (
        <span key={p.key} className="count-part">
          {i > 0 ? ', ' : ''}
          {p}
        </span>
      ))}
    </>
  );
}

/** Faces matching a query, a page at a time. Cancels stale requests. */
function useFaces(query: FaceQuery, epoch: number, keepPlace = false) {
  const [items, setItems] = useState<Face[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [n, setN] = useState(0);
  const controller = useRef<AbortController | null>(null);
  const qKey = JSON.stringify(query);
  const itemsRef = useRef(items);
  itemsRef.current = items;
  // Faces taken out locally (decided here). An answer to a request that started before that must not bring them back.
  const changeSeq = useRef(0);
  const removedAt = useRef(new Map<number, number>());
  const notRemovedSince = (started: number) => (f: Face) => (removedAt.current.get(f.id) ?? 0) <= started;

  const fetchPage = useCallback(
    (from: string | null, append: boolean) => {
      controller.current?.abort();
      const c = new AbortController();
      controller.current = c;
      setLoading(true);
      const started = changeSeq.current;
      call(api.GET('/faces', { params: { query: { ...(JSON.parse(qKey) as FaceQuery), cursor: from ?? undefined, limit: 60 } }, signal: c.signal }))
        .then((page) => {
          const fresh = page.items.filter(notRemovedSince(started));
          setItems((old) => (append ? [...old, ...fresh] : fresh));
          setCursor(page.next_cursor);
          setError(null);
        })
        .catch((e) => {
          if (!isAbort(e)) setError(e);
        })
        .finally(() => {
          if (!c.signal.aborted) setLoading(false);
        });
    },
    [qKey],
  );

  const reload = useCallback(() => setN((x) => x + 1), []);
  useAutoRetry(error, loading, reload);
  /** Every face of the query, reading the pages that are not loaded yet (for "Select all"). */
  const loadAll = useCallback(
    async (onCount: (n: number) => void) => {
      const all = new Map<number, Face>();
      let from: string | null = null;
      do {
        const page: { items: Face[]; next_cursor: string | null } = await call(api.GET('/faces', { params: { query: { ...(JSON.parse(qKey) as FaceQuery), cursor: from ?? undefined, limit: 500 } } }));
        for (const f of page.items) all.set(f.id, f);
        from = page.next_cursor;
        onCount(all.size);
      } while (from !== null && all.size < 20000);
      return [...all.values()];
    },
    [qKey],
  );

  /** Read the list again as far as it was loaded, so the place in it is kept. */
  const refresh = useCallback(async () => {
    controller.current?.abort();
    const c = new AbortController();
    controller.current = c;
    const want = itemsRef.current.length;
    const started = changeSeq.current;
    try {
      const all = new Map<number, Face>();
      let from: string | null = null;
      do {
        const page: { items: Face[]; next_cursor: string | null } = await call(api.GET('/faces', { params: { query: { ...(JSON.parse(qKey) as FaceQuery), cursor: from ?? undefined, limit: 60 } }, signal: c.signal }));
        for (const f of page.items) all.set(f.id, f);
        from = page.next_cursor;
      } while (from !== null && all.size < want);
      if (c.signal.aborted) return;
      setItems([...all.values()].filter(notRemovedSince(started)));
      setCursor(from);
      setError(null);
    } catch (e) {
      if (!isAbort(e)) setError(e);
    }
  }, [qKey]);

  // With `keepPlace`, a new epoch or reload reads the loaded pages again in place instead of starting over.
  const seenKey = useRef<string | null>(null);
  useEffect(() => {
    if (keepPlace && seenKey.current === qKey && itemsRef.current.length > 0) void refresh();
    else fetchPage(null, false);
    seenKey.current = qKey;
    return () => controller.current?.abort();
  }, [fetchPage, refresh, qKey, keepPlace, epoch, n]);
  /** Take faces out of the loaded list at once (they were decided here). */
  const remove = useCallback((ids: readonly number[]) => {
    changeSeq.current += 1;
    for (const id of ids) removedAt.current.set(id, changeSeq.current);
    setItems((old) => old.filter((f) => !ids.includes(f.id)));
  }, []);

  return { items, loading, error, hasMore: cursor !== null, loadMore: () => cursor && fetchPage(cursor, true), reload, loadAll, refresh, remove };
}

function WorkerNote() {
  const online = useLive((s) => s.status?.worker_online);
  if (online !== false) return null;
  return (
    <p className="hint" role="status" data-testid="people-worker-off">
      {t('peopleWorkerOff')}
    </p>
  );
}

const REVEAL_DELAY_MS = 250;
const ALL_SCOPE: RevealScope = { all: true };
const PickCtx = createContext<{ chosenHere: boolean } | null>(null);

/**
 * The crop of one face. In a list that leads to photos it is a button: it shows the face's photo in the
 * main window (Enter or a double click opens it). Without such a list it is just the picture.
 */
function FacePick({ face, index }: { face: Face; index: number }) {
  const ctx = useContext(PickCtx);
  const chosen = useFaceFocus((s) => s.chosen === face.id);
  const moment = face.video_ms !== null && face.video_ms !== undefined ? formatMoment(face.video_ms) : null;
  const crop = <LazyFaceThumb faceId={face.id} revision={face.revision} label={t('faceCrop', { n: index + 1 })} />;
  // A face found in a video is marked, with the moment it appears.
  const thumb =
    moment === null ? (
      crop
    ) : (
      <span className="face-video" data-testid="face-from-video" title={t('faceFromVideo', { time: moment })}>
        {crop}
        <span className="face-video-badge" aria-label={t('faceFromVideo', { time: moment })}>
          {t('faceFromVideoBadge')} {moment}
        </span>
      </span>
    );
  if (!ctx) return thumb;
  return (
    <button
      type="button"
      className={`face-pick${chosen ? ' chosen' : ''}`}
      data-testid="face-pick"
      data-face-pick={face.id}
      aria-pressed={chosen}
      aria-label={t('faceShowPhoto', { n: index + 1 })}
      title={t('faceOpenPhoto', { n: index + 1 })}
      tabIndex={chosen || (!ctx.chosenHere && index === 0) ? 0 : -1}
    >
      {thumb}
    </button>
  );
}

/** The nearest face above or below, by position on screen. */
function neighbourFace(list: HTMLElement, from: HTMLElement, direction: 1 | -1): HTMLElement | null {
  const r = from.getBoundingClientRect();
  const buttons = [...list.querySelectorAll<HTMLElement>('button.face-pick')];
  let best: HTMLElement | null = null;
  let bestScore = Infinity;
  for (const b of buttons) {
    const q = b.getBoundingClientRect();
    const dy = (q.top - r.top) * direction;
    if (dy <= 2) continue;
    const score = dy * 1000 + Math.abs(q.left - r.left);
    if (score < bestScore) {
      best = b;
      bestScore = score;
    }
  }
  return best;
}

/** The scrolling box of the panel that holds a list. */
function scrollBox(el: HTMLElement): HTMLElement | null {
  return el.closest<HTMLElement>('.panel') ?? el.parentElement;
}

function FaceGrid({ faces, children, loading, hasMore, loadMore, scope }: { faces: Face[]; children: (f: Face, i: number) => React.ReactNode; loading: boolean; hasMore: boolean; loadMore: () => void; scope?: RevealScope }) {
  const list = useRef<HTMLUListElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const chosenId = useFaceFocus((s) => s.chosen);
  const chosenHere = faces.some((f) => f.id === chosenId);
  const byId = (id: number) => faces.find((f) => f.id === id);

  // Leaving the list ends the pending follow and the mark.
  const latest = useRef(faces);
  latest.current = faces;
  useEffect(
    () => () => {
      clearTimeout(timer.current);
      if (latest.current.some((f) => f.id === useFaceFocus.getState().chosen)) useFaceFocus.getState().choose(null);
    },
    [],
  );

  // A photo selected in the main window marks its face here and brings it into view.
  const selected = useSelection((s) => s.ids);
  useEffect(() => {
    if (!scope || selected.size !== 1) return;
    const [assetId] = [...selected];
    const focus = useFaceFocus.getState();
    if (focus.asset === assetId) return;
    const face = faces.find((f) => f.asset_id === assetId);
    if (!face) return;
    focus.choose(face.id, face.asset_id);
    requestAnimationFrame(() => list.current?.querySelector<HTMLElement>(`[data-face-pick="${face.id}"]`)?.scrollIntoView?.({ block: 'nearest' }));
  }, [selected, faces, scope]);

  function show(face: Face, open: boolean, immediate: boolean) {
    if (!scope) return;
    useFaceFocus.getState().choose(face.id, face.asset_id);
    clearTimeout(timer.current);
    const go = () => useReveal.getState().reveal(face.asset_id, scope, open, face.video_ms !== null && face.video_ms !== undefined);
    if (immediate) go();
    else timer.current = setTimeout(go, REVEAL_DELAY_MS);
  }
  const faceOf = (el: EventTarget | null) => {
    const b = (el as HTMLElement | null)?.closest<HTMLElement>('[data-face-pick]');
    return b ? byId(Number(b.dataset['facePick'])) : undefined;
  };

  function onClick(e: React.MouseEvent) {
    const face = faceOf(e.target);
    if (face) show(face, false, true);
  }
  function onDoubleClick(e: React.MouseEvent) {
    const face = faceOf(e.target);
    if (face) show(face, true, true);
  }
  function onKeyDown(e: React.KeyboardEvent) {
    const button = (e.target as HTMLElement).closest<HTMLElement>('button.face-pick');
    const face = faceOf(e.target);
    if (!button || !face || !list.current) return;
    if (e.key === 'Enter') {
      e.preventDefault();
      show(face, true, true);
      return;
    }
    const rtl = getComputedStyle(list.current).direction === 'rtl';
    const index = faces.findIndex((f) => f.id === face.id);
    let target: Face | undefined;
    if (e.key === 'ArrowRight' || e.key === 'ArrowLeft') target = faces[index + ((e.key === 'ArrowRight') === !rtl ? 1 : -1)];
    else if (e.key === 'Home') target = faces[0];
    else if (e.key === 'End') target = faces[faces.length - 1];
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      const near = neighbourFace(list.current, button, e.key === 'ArrowDown' ? 1 : -1);
      target = near ? byId(Number(near.dataset['facePick'])) : undefined;
    } else return;
    e.preventDefault();
    if (!target) return;
    show(target, false, false);
    // The focused face is the tab stop now; wait for the new tab stop to render before moving the focus.
    requestAnimationFrame(() => list.current?.querySelector<HTMLElement>(`[data-face-pick="${target!.id}"]`)?.focus());
  }

  // Ctrl+wheel: another face size, keeping the face under the pointer where it was.
  const chosenSize = useFaceSize((s) => s.page);
  // Never wider than the panel: a face of 256 px in a 260 px sidebar would add a horizontal scrollbar.
  const [gridWidth, setGridWidth] = useState(0);
  useEffect(() => {
    const el = list.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => setGridWidth(Math.floor(el.getBoundingClientRect().width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const faceSize = shownFaceSize(chosenSize, gridWidth);
  const carry = useRef(0);
  const anchor = useRef<{ id: string; offset: number } | null>(null);
  function onWheel(e: React.WheelEvent) {
    if (!e.ctrlKey) return;
    const next = wheelSize(PAGE_FACE, chosenSize, e.deltaY, carry.current);
    carry.current = next.carry;
    if (next.size === chosenSize) return;
    const cell = (e.target as HTMLElement).closest<HTMLElement>('[data-face-id]');
    const box = list.current ? scrollBox(list.current) : null;
    anchor.current = cell && box ? { id: cell.dataset['faceId']!, offset: cell.getBoundingClientRect().top - box.getBoundingClientRect().top } : null;
    useFaceSize.getState().setPage(next.size);
  }
  useLayoutEffect(() => {
    const a = anchor.current;
    anchor.current = null;
    if (!a || !list.current) return;
    const box = scrollBox(list.current);
    const cell = list.current.querySelector<HTMLElement>(`[data-face-id="${a.id}"]`);
    if (!box || !cell) return;
    box.scrollTop += cell.getBoundingClientRect().top - box.getBoundingClientRect().top - a.offset;
  }, [faceSize]);

  return (
    <>
      {faces.length === 0 && !loading && <p className="hint">{t('peopleNoFaces')}</p>}
      <PickCtx.Provider value={scope ? { chosenHere } : null}>
        {/* The keys and clicks are handled for the face buttons inside (event delegation). */}
        {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
        <ul ref={list} className="plain face-grid" style={{ '--face-page': `${faceSize}px` } as React.CSSProperties} onWheel={onWheel} aria-label={scope ? t('facesLabel') : undefined} onClick={scope ? onClick : undefined} onDoubleClick={scope ? onDoubleClick : undefined} onKeyDown={scope ? onKeyDown : undefined}>
          {faces.map((f, i) => (
            <li key={f.id} className={`face-cell${f.id === chosenId && scope ? ' chosen' : ''}`} data-testid="face-cell" data-face-id={f.id}>
              {children(f, i)}
            </li>
          ))}
        </ul>
      </PickCtx.Provider>
      {hasMore && (
        <button type="button" disabled={loading} onClick={loadMore}>
          {t('loadMore')}
        </button>
      )}
    </>
  );
}

/** Report what a batch of decisions did, and say so when some were skipped. */
function report(out: { applied: number; conflicts: number; merged: number; missing: number }): void {
  if (out.conflicts + out.merged + out.missing > 0) toastError(t('faceOutdated'));
}

function SuggestionCell({ face, index, onDone }: { face: Face; index: number; onDone: () => void }) {
  const selecting = useContext(SuggestBulkCtx)?.selecting ?? false;
  const name = face.person_name ?? '';
  async function go(action: 'confirm' | 'reject') {
    try {
      report(await decideFaces([face], action, face.person_id ?? undefined));
    } catch (e) {
      toastError(errorMessage(e));
    }
    onDone();
  }
  return (
    <>
      <SuggestTick face={face} />
      <FacePick face={face} index={index} />
      <span dir="auto" className="face-name">
        {t('faceSuggestedAs', { name })}
      </span>
      <span className="face-actions" hidden={selecting}>
        <button type="button" data-testid="face-confirm" className="chip-btn" aria-label={t('faceConfirm', { name })} title={t('faceConfirm', { name })} onClick={() => void go('confirm')}>
          ✓
        </button>
        <button type="button" data-testid="face-reject" className="chip-btn" aria-label={t('faceReject', { name })} title={t('faceReject', { name })} onClick={() => void go('reject')}>
          ×
        </button>
      </span>
    </>
  );
}

/** Suggested faces with one-by-one answers and "Select several" for answering many at once. */
function SuggestedFaces({ faces, onChanged }: { faces: ReturnType<typeof useFaces>; onChanged: () => void }) {
  const bulk = useSuggestBulk({
    faces: faces.items,
    loadAll: faces.loadAll,
    afterRun: async () => {
      await faces.refresh();
      onChanged();
    },
  });
  return (
    <SuggestBulkCtx.Provider value={bulk}>
      <SuggestBar bulk={bulk} />
      <FaceGrid faces={faces.items} loading={faces.loading} hasMore={faces.hasMore} loadMore={faces.loadMore} scope={ALL_SCOPE}>
        {(f, i) => <SuggestionCell face={f} index={i} onDone={onChanged} />}
      </FaceGrid>
    </SuggestBulkCtx.Provider>
  );
}

function SuggestionsView() {
  const epoch = useLive((s) => s.peopleEpoch);
  const faces = useFaces({ status: 'suggested' }, epoch);
  return (
    <div data-testid="suggestions-view">
      {faces.items.length === 0 && !faces.loading && <p className="hint">{t('suggestionsNone')}</p>}
      <SuggestedFaces faces={faces} onChanged={faces.reload} />
    </div>
  );
}

// ---- unknown people ------------------------------------------------------------------------

function UnknownCell({ face, index, onDone }: { face: Face; index: number; onDone: (applied: boolean) => void }) {
  const selecting = useContext(UnknownBulkCtx)?.selecting ?? false;
  async function back() {
    let applied = false;
    try {
      const out = await decideFaces([face], 'clear');
      report(out);
      applied = out.applied > 0;
      if (applied) toast(t('unknownResultBackOne'));
    } catch (e) {
      toastError(errorMessage(e));
    }
    onDone(applied);
  }
  return (
    <>
      <UnknownTick face={face} index={index} />
      <FacePick face={face} index={index} />
      <span className="face-actions" hidden={selecting}>
        <button type="button" className="link" data-testid="unknown-face-back" aria-label={`${t('unknownBringBack')} (${t('faceCrop', { n: index + 1 })})`} onClick={() => void back()}>
          {t('unknownBringBack')}
        </button>
      </span>
    </>
  );
}

/** Faces marked as unknown people (not the ones marked "not a face"), newest first, with "Select several". */
function UnknownView({ onBack }: { onBack: () => void }) {
  const epoch = useLive((s) => s.peopleEpoch);
  const faces = useFaces({ status: 'ignored' }, epoch, true);
  const { refresh } = faces;
  const bulk = useUnknownBulk({
    faces: faces.items,
    loadAll: faces.loadAll,
    afterRun: async (settled) => {
      faces.remove(settled);
      await refresh();
    },
  });
  return (
    <div data-testid="unknown-view">
      <div className="row">
        <button type="button" data-testid="unknown-back" onClick={onBack}>
          ← {t('peopleBack')}
        </button>
      </div>
      <h3>{t('peopleUnknown')}</h3>
      <p className="hint">{t('unknownIntro')}</p>
      {faces.items.length === 0 && !faces.loading && <p className="hint" data-testid="unknown-none">{t('unknownNone')}</p>}
      <UnknownBulkCtx.Provider value={bulk}>
        <UnknownBar bulk={bulk} />
        <FaceGrid faces={faces.items} loading={faces.loading} hasMore={faces.hasMore} loadMore={faces.loadMore} scope={ALL_SCOPE}>
          {(f, i) => <UnknownCell face={f} index={i} onDone={(applied) => (applied ? faces.remove([f.id]) : void faces.refresh())} />}
        </FaceGrid>
      </UnknownBulkCtx.Provider>
    </div>
  );
}

// ---- groups --------------------------------------------------------------------------------

const NO_HINT_KEY = 'mm.groupNoHint.seen';

/** The note that "No" cannot be undone is shown until the first time somebody says No. */
function useNoHint(): { show: boolean; seen: () => void } {
  const [show, setShow] = useState(() => {
    try {
      return localStorage.getItem(NO_HINT_KEY) === null;
    } catch {
      return false;
    }
  });
  return {
    show,
    seen: () => {
      setShow(false);
      try {
        localStorage.setItem(NO_HINT_KEY, '1');
      } catch {
        // Fine: the note then shows again next time.
      }
    },
  };
}

/**
 * Say yes (`confirm`) or no (`reject`) to a group's suggested person, or name or ignore the group. The
 * main window's view of the group is kept consistent. A revision conflict is sent once more: the
 * server decides on the faces that are still undecided. Resolves to the result; a group that is
 * gone (404) resolves to null after the usual message.
 */
async function sendGroupDecision(id: number, action: 'confirm' | 'reject' | 'ignore', personId?: number, exclude: number[] = [], bulk = false) {
  // Named or ignored from the main window's view of this group: the regrouping that follows must not drop it.
  const shownHere = action !== 'reject' && useBrowse.getState().filter.face_cluster_id === id;
  if (shownHere) beginDecision(id);
  const body = { action, ...(personId !== undefined ? { person_id: personId } : {}), exclude_face_ids: exclude };
  try {
    let result;
    try {
      result = await call(api.POST('/face-clusters/{id}/decision', { params: { path: { id } }, body }));
    } catch (e) {
      if (!(e instanceof ApiError && e.code === 'revision_conflict')) throw e;
      result = await call(api.POST('/face-clusters/{id}/decision', { params: { path: { id } }, body }));
    }
    if (shownHere && useBrowse.getState().filter.face_cluster_id === id) {
      // A bulk run must not jump the main window to a person once per group.
      if (action === 'confirm' && personId !== undefined && !bulk) useBrowse.getState().showPerson(personId);
      else useBrowse.getState().showAll();
    }
    return result;
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      // In a bulk run the one result message tells how many groups were gone.
      if (!bulk) toast(t('groupGone'));
      if (shownHere) useBrowse.getState().dropGroup(false);
      return null;
    }
    throw e;
  } finally {
    if (shownHere) endDecision();
  }
}

/** "Looks like Dana?" with Yes and No. Both are off while an answer is on its way. */
function GroupSuggestion({ suggestion, busy, onYes, onNo, pick }: { suggestion: NonNullable<FaceCluster['suggestion']>; busy: boolean; onYes: () => void; onNo: () => void; pick?: ReactNode }) {
  const name = iso(suggestion.person_name);
  return (
    <div className="group-suggest" role="group" aria-label={t('groupSuggestLooks', { name })} data-testid="group-suggestion">
      {pick}
      <span className="group-suggest-text" dir="auto">
        {t('groupSuggestLooks', { name })}
      </span>
      <span className="group-suggest-buttons">
        <button type="button" data-testid="group-suggest-yes" disabled={busy} aria-label={t('groupSuggestYesLabel', { name })} onClick={onYes}>
          {t('groupSuggestYes')}
        </button>
        <button type="button" data-testid="group-suggest-no" disabled={busy} aria-label={t('groupSuggestNoLabel', { name })} title={t('groupSuggestNoHint')} onClick={onNo}>
          {t('groupSuggestNo')}
        </button>
      </span>
    </div>
  );
}

function namedToast(changed: number, name: string): void {
  toast(changed === 1 ? t('groupSuggestNamedOne', { name: iso(name) }) : t('groupSuggestNamed', { count: changed, name: iso(name) }));
}

function GroupDetail({ id, count, photos, suggestion, onBack, onChanged, onRefresh }: { id: number; count: number; photos: number; suggestion: FaceCluster['suggestion']; onBack: () => void; onChanged: () => void; onRefresh: () => void }) {
  const epoch = useLive((s) => s.clustersEpoch);
  const faces = useFaces({ cluster_id: id, undecided: true }, epoch);
  const [left, setLeft] = useState<Set<number>>(new Set());
  const [naming, setNaming] = useState(false);
  const [single, setSingle] = useState<Face | null>(null);
  const [ignoring, setIgnoring] = useState(false);
  const [answering, setAnswering] = useState(false);
  const hint = useNoHint();
  const gone = faces.error instanceof ApiError && faces.error.status === 404;
  const groupScope = useMemo<RevealScope>(() => ({ group: id }), [id]);

  useEffect(() => {
    if (gone) {
      toast(t('groupGone'));
      onBack();
    }
  }, [gone, onBack]);

  function toggle(fid: number) {
    setLeft((old) => {
      const next = new Set(old);
      if (!next.delete(fid)) next.add(fid);
      return next;
    });
  }

  async function decide(action: 'confirm' | 'ignore', personId?: number) {
    await sendGroupDecision(id, action, personId, [...left]);
    onChanged();
    onBack();
  }

  async function answer(action: 'confirm' | 'reject') {
    if (!suggestion || answering) return;
    setAnswering(true);
    try {
      const result = await sendGroupDecision(id, action, suggestion.person_id, [...left]);
      if (action === 'reject') hint.seen();
      if (!result) {
        onChanged();
        onBack();
      } else if (action === 'confirm') {
        namedToast(result.changed, suggestion.person_name);
        onChanged();
        onBack();
      } else {
        // The group stays open; it now shows the next suggestion or none.
        onRefresh();
        faces.reload();
      }
    } catch (e) {
      toastError(errorMessage(e));
    } finally {
      setAnswering(false);
    }
  }

  async function nameOne(face: Face, person: Person) {
    report(await decideFaces([face], 'confirm', person.id));
    faces.reload();
    onChanged();
  }

  return (
    <div data-testid="group-detail">
      <div className="row">
        <button type="button" onClick={onBack}>
          ← {t('peopleBack')}
        </button>
      </div>
      <p className="meta">{t('peopleFaces', { count })}</p>
      {suggestion && <GroupSuggestion suggestion={suggestion} busy={answering} onYes={() => void answer('confirm')} onNo={() => void answer('reject')} />}
      {suggestion && hint.show && (
        <p className="hint" data-testid="group-no-hint">
          {t('groupSuggestNoHint')}
        </p>
      )}
      <div className="row wrap">
        <button type="button" data-testid="group-show" disabled={photos === 0} onClick={() => useBrowse.getState().showGroup(id, count)}>
          {t('peopleShowPhotosN', { count: photos })}
        </button>
        <button type="button" className="primary" data-testid="group-name" onClick={() => setNaming(true)}>
          {t('groupName')}
        </button>
        <button type="button" data-testid="group-ignore" onClick={() => setIgnoring(true)}>
          {t('groupIgnore')}
        </button>
      </div>
      {/* Video faces are never in groups; the server leaves them out, this keeps a stray one away too. */}
      <FaceGrid faces={faces.items.filter((f) => f.video_ms == null)} loading={faces.loading} hasMore={faces.hasMore} loadMore={faces.loadMore} scope={groupScope}>
        {(f, i) => (
          <>
            <FacePick face={f} index={i} />
            <span className="face-actions">
              <button type="button" className="link" aria-pressed={left.has(f.id)} data-testid="face-leave" onClick={() => toggle(f.id)}>
                {left.has(f.id) ? t('groupInclude') : t('groupKeep')}
              </button>
              <button type="button" className="link" aria-label={`${t('faceAssign')} (${t('faceCrop', { n: i + 1 })})`} onClick={() => setSingle(f)}>
                {t('faceAssign')}
              </button>
            </span>
          </>
        )}
      </FaceGrid>
      {naming && <PersonPicker title={t('groupName')} onPick={(p) => decide('confirm', p.id)} onClose={() => setNaming(false)} />}
      {single && <PersonPicker title={t('faceAssign')} onPick={(p) => nameOne(single, p)} onClose={() => setSingle(null)} />}
      {ignoring && (
        <Dialog title={t('groupIgnore')} onClose={() => setIgnoring(false)}>
          <p>{t('groupIgnoreConfirm')}</p>
          <div className="row end">
            <button type="button" onClick={() => setIgnoring(false)}>
              {t('cancel')}
            </button>
            <button
              type="button"
              className="primary"
              data-autofocus
              data-testid="group-ignore-confirm"
              onClick={() => {
                setIgnoring(false);
                decide('ignore').catch((e) => toastError(errorMessage(e)));
              }}
            >
              {t('groupIgnore')}
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}

const GROUP_PAGE = 50;
/** The most groups one request may ask for (the contract's maximum), used to load the rest of the list in a few requests. */
const GROUP_BULK = 500;
/** Page size when reading only the groups that have a suggestion: small, so little more than they is loaded. */
const GROUP_SUGGESTED_PAGE = 100;
/** Refreshes caused by events are at least this far apart. */
const REFRESH_EVERY_MS = 3000;
/** Wait before a failed check of the selection after a reconnect is tried again. */
const VERIFY_RETRY_MS = 2000;

/** Groups of unnamed faces, 50 at a time (often 900 or more). A new grouping starts over. */
function useGroups(epoch: number) {
  const [items, setItems] = useState<FaceCluster[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  /** `suggested_total` of the first page, or null when the server did not send it (then the loaded groups are counted). */
  const [suggestedTotal, setSuggestedTotal] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [n, setN] = useState(0);
  const controller = useRef<AbortController | null>(null);
  const bulk = useRef<AbortController | null>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const state = useRef<{ items: FaceCluster[] | null; cursor: string | null }>({ items: null, cursor: null });
  state.current = { items, cursor };

  const fetchPage = useCallback((from: string | null) => {
    bulk.current?.abort();
    controller.current?.abort();
    const c = new AbortController();
    controller.current = c;
    setLoading(true);
    call(api.GET('/face-clusters', { params: { query: { limit: GROUP_PAGE, ...(from ? { cursor: from } : {}) } }, signal: c.signal }))
      .then((page) => {
        setItems((old) => {
          if (!from || !old) return page.items;
          const seen = new Set(old.map((g) => g.id));
          return [...old, ...page.items.filter((g) => !seen.has(g.id))];
        });
        setCursor(page.next_cursor);
        // Only the first page carries the total; later pages keep it.
        if (!from) setSuggestedTotal(page.suggested_total ?? null);
      })
      .catch((e) => {
        if (isAbort(e)) return;
        // The groups were replaced between two pages: start again from the first.
        if (from && e instanceof ApiError && e.status === 404) fetchPage(null);
      })
      .finally(() => {
        if (!c.signal.aborted) setLoading(false);
      });
  }, []);

  useEffect(() => {
    fetchPage(null);
    return () => {
      controller.current?.abort();
      bulk.current?.abort();
      refreshing.current?.abort();
    };
  }, [fetchPage, epoch, n]);

  /**
   * Read every remaining page, keeping the order. Resolves true when the end was reached, false when
   * stopped or failed. If the groups were rebuilt (404 on the cursor) it starts over once.
   */
  const loadPages = useCallback(async (limit: number, enough?: (all: FaceCluster[]) => boolean): Promise<{ ok: boolean; items: FaceCluster[] }> => {
    let acc: FaceCluster[] = state.current.items ?? [];
    if (state.current.cursor === null) return { ok: false, items: acc };
    controller.current?.abort();
    bulk.current?.abort();
    const c = new AbortController();
    bulk.current = c;
    setLoading(true);
    let from: string | null = state.current.cursor;
    let restarted = false;
    setProgress(acc.length);
    try {
      for (;;) {
        let page;
        try {
          page = await call(api.GET('/face-clusters', { params: { query: { limit, ...(from ? { cursor: from } : {}) } }, signal: c.signal }));
        } catch (e) {
          if (isAbort(e)) return { ok: false, items: acc };
          if (from && !restarted && e instanceof ApiError && e.status === 404) {
            restarted = true;
            from = null;
            acc = [];
            continue;
          }
          toastError(t('groupsLoadFailed'));
          return { ok: false, items: acc };
        }
        const seen = new Set(acc.map((g) => g.id));
        if (!seen.size && page.suggested_total !== undefined) setSuggestedTotal(page.suggested_total);
        acc = [...acc, ...page.items.filter((g) => !seen.has(g.id))];
        from = page.next_cursor;
        setItems(acc);
        setCursor(from);
        setProgress(acc.length);
        if (from === null || enough?.(acc)) return { ok: true, items: acc };
      }
    } finally {
      if (bulk.current === c) {
        bulk.current = null;
        setProgress(null);
        setLoading(false);
      }
    }
  }, []);
  const loadAll = useCallback(async (): Promise<boolean> => (await loadPages(GROUP_BULK)).ok, [loadPages]);
  /** Read pages until a group without a suggestion appears (the suggested ones come first). Resolves to the loaded list, or null when stopped or failed. */
  const loadSuggested = useCallback(async (): Promise<FaceCluster[] | null> => {
    const have = state.current.items ?? [];
    if (state.current.cursor === null || have.some((g) => !g.suggestion)) return have;
    const r = await loadPages(GROUP_SUGGESTED_PAGE, (all) => all.some((g) => !g.suggestion));
    return r.ok ? r.items : null;
  }, [loadPages]);

  const refreshing = useRef<AbortController | null>(null);
  /** A resync is reading the list: a plain refresh must not abort it (it would leave the check undone). */
  const resyncing = useRef(false);
  /**
   * Bring the loaded groups up to date (new suggestions, a group that was named) without starting over:
   * the same number of groups is read again from the first page, and the list is replaced in place,
   * so the scroll position, the open group and any half-made choice stay.
   */
  const refresh = useCallback(async () => {
    const want = state.current.items?.length ?? 0;
    if (want === 0 || bulk.current || resyncing.current) return;
    refreshing.current?.abort();
    const c = new AbortController();
    refreshing.current = c;
    try {
      let from: string | null = null;
      let acc: FaceCluster[] = [];
      let total: number | null = null;
      for (;;) {
        const page: { items: FaceCluster[]; next_cursor: string | null; suggested_total?: number } = await call(api.GET('/face-clusters', { params: { query: { limit: GROUP_BULK, ...(from ? { cursor: from } : {}) } }, signal: c.signal }));
        if (!from) total = page.suggested_total ?? null;
        const seen = new Set(acc.map((g) => g.id));
        acc = [...acc, ...page.items.filter((g) => !seen.has(g.id))];
        from = page.next_cursor;
        if (from === null || acc.length >= want) break;
      }
      // Pages loaded meanwhile (or an answer to another request) win over this one.
      if (c.signal.aborted || bulk.current || (state.current.items?.length ?? 0) !== want) return;
      setItems(acc);
      setCursor(from);
      setSuggestedTotal(total);
    } catch {
      // Cancelled, or the groups were replaced (the other event reloads them).
    }
  }, []);

  /**
   * After a reconnect or a resync: read the groups again from the first page, at least as many as were
   * loaded and, when given, until every ID in `mustFind` was seen or the list ended. The list is replaced
   * in place, so it does not shrink to the first page. Resolves to the new list, or null when not done.
   */
  const resync = useCallback(async (mustFind: number[]): Promise<{ items: FaceCluster[]; ended: boolean } | null> => {
    const want = state.current.items?.length ?? 0;
    if (want === 0 || bulk.current || resyncing.current) return null;
    refreshing.current?.abort();
    const c = new AbortController();
    refreshing.current = c;
    resyncing.current = true;
    try {
      let from: string | null = null;
      let acc: FaceCluster[] = [];
      let total: number | null = null;
      for (;;) {
        const page: { items: FaceCluster[]; next_cursor: string | null; suggested_total?: number } = await call(api.GET('/face-clusters', { params: { query: { limit: GROUP_BULK, ...(from ? { cursor: from } : {}) } }, signal: c.signal }));
        if (!from) total = page.suggested_total ?? null;
        const seen = new Set(acc.map((g) => g.id));
        acc = [...acc, ...page.items.filter((g) => !seen.has(g.id))];
        from = page.next_cursor;
        if (from === null) break;
        if (acc.length >= want) {
          const have = new Set(acc.map((g) => g.id));
          if (mustFind.every((id) => have.has(id))) break;
        }
      }
      if (c.signal.aborted || bulk.current) return null;
      setItems(acc);
      setCursor(from);
      setSuggestedTotal(total);
      return { items: acc, ended: from === null };
    } catch {
      return null;
    } finally {
      resyncing.current = false;
    }
  }, []);

  return {
    items,
    loading,
    hasMore: cursor !== null,
    suggestedTotal,
    refresh,
    resync,
    progress,
    loadMore: () => cursor && fetchPage(cursor),
    loadAll,
    loadSuggested,
    stop: () => bulk.current?.abort(),
    reload: () => setN((x) => x + 1),
  };
}


/** Focus a group's card once it is in the page (a virtual list draws it after the scroll). */
function focusGroup(root: HTMLElement | null, id: number, tries = 12): void {
  const card = root?.querySelector<HTMLButtonElement>(`[data-cluster-id="${id}"]`);
  if (card) {
    card.focus();
    return;
  }
  if (tries > 0) requestAnimationFrame(() => focusGroup(root, id, tries - 1));
}

export interface GroupActs {
  open: (g: FaceCluster) => void;
  menu: (g: FaceCluster) => MenuItem[];
  goTo: (index: number, align: 'start' | 'end' | 'auto') => void;
  answer: (g: FaceCluster, action: 'confirm' | 'reject') => Promise<void>;
  togglePick: (g: FaceCluster, range: boolean) => void;
}

/** One row of the groups list. Memoised: a scroll step that only moves the window leaves drawn rows alone. */
export const GroupRow = memo(function GroupRow({ g, heading, index, total, top, measure, current, shown, locked, busy, selecting, picked, acts, samples = 4 }: {
  g: FaceCluster;
  /** How many sample faces to draw (more when the faces are small and the row is wide). */
  samples?: number;
  /** A title above this row (the first suggested group, the first one without a suggestion). */
  heading?: string | null;
  index: number;
  total: number;
  top: number;
  measure: (el: HTMLLIElement | null) => void;
  current: boolean;
  shown: boolean;
  locked: boolean;
  busy: boolean;
  selecting: boolean;
  picked: boolean;
  acts: GroupActs;
}) {
  const shiftSpace = useRef(false);
  const pickBox = selecting ? (

              <label className="group-pick">
                <input
                  type="checkbox"
                  data-testid="group-pick"
                  data-cluster-id={g.id}
                  checked={picked}
                  disabled={locked}
                  aria-label={g.suggestion ? t('groupsPickLabel', { count: g.face_count, name: iso(g.suggestion.person_name) }) : t('groupsPickLabelUnnamed', { count: g.face_count })}
                  onChange={() => undefined}
                  onClick={(e) => acts.togglePick(g, e.shiftKey)}
                  onKeyDown={(e) => {
                    if (e.key === ' ' && e.shiftKey) {
                      e.preventDefault();
                      shiftSpace.current = true;
                      acts.togglePick(g, true);
                    }
                  }}
                  onKeyUp={(e) => {
                    // The key-up of Shift+Space would click the box again.
                    if (e.key === ' ' && shiftSpace.current) {
                      e.preventDefault();
                      shiftSpace.current = false;
                    }
                  }}
                />
                <span aria-hidden="true">{t('groupsPick')}</span>
              </label>
  ) : undefined;
  return (
    <li data-index={index} ref={measure} aria-setsize={total} aria-posinset={index + 1} style={{ transform: `translateY(${top}px)` }}>
      {heading && (
        <p className="group-heading" role="heading" aria-level={3} data-testid="group-heading">
          {heading}
        </p>
      )}
      <button
        type="button"
        className={`group-card${current ? ' current' : ''}`}
        data-testid="group-card"
        data-cluster-id={g.id}
        data-shown={shown ? 'true' : undefined}
        aria-current={current ? 'true' : undefined}
        aria-label={t('groupOpen', { count: g.face_count })}
        disabled={locked}
        onClick={() => acts.open(g)}
        onContextMenu={(e) => showMenu(e, acts.menu(g))}
        onKeyDown={(e) => {
          menuKey(e, acts.menu(g));
          if (e.defaultPrevented) return;
          if (e.key === 'ArrowDown' && index < total - 1) {
            e.preventDefault();
            acts.goTo(index + 1, 'auto');
          } else if (e.key === 'ArrowUp' && index > 0) {
            e.preventDefault();
            acts.goTo(index - 1, 'auto');
          } else if (e.key === 'Home' || e.key === 'End') {
            // The first or last loaded group: scroll there, then focus its card.
            e.preventDefault();
            if (e.key === 'Home') acts.goTo(0, 'start');
            else acts.goTo(total - 1, 'end');
          }
        }}
      >
        <span className="group-samples" aria-hidden="true">
          {g.sample_face_ids.slice(0, samples).map((fid) => (
            // The virtual list draws only rows near the view, so the crop is requested at once.
            <FaceThumb key={fid} faceId={fid} revision={0} label="" />
          ))}
        </span>
        <span className="count">{g.face_count}</span>
      </button>
      {g.suggestion && (
        <GroupSuggestion
          suggestion={g.suggestion}
          busy={busy || locked}
          onYes={() => void acts.answer(g, 'confirm')}
          onNo={() => void acts.answer(g, 'reject')}
          pick={pickBox}
        />
      )}
      {!g.suggestion && pickBox && <div className="group-suggest">{pickBox}</div>}
    </li>
  );
});

function GroupsView({ onNamed }: { onNamed: () => void }) {
  // Only `face_clusters.changed` makes every group ID invalid; a reconnect or resync reads the list again in place.
  const epoch = useLive((s) => s.groupsReplaced);
  const syncEpoch = useLive((s) => s.clustersEpoch);
  const suggestionsEpoch = useLive((s) => s.suggestionsEpoch);
  const groups = useGroups(epoch);
  const [open, setOpen] = useState<{ id: number; count: number; photos: number } | null>(null);
  // The group last opened stays marked after going back; the group shown in the main window is marked too.
  const [lastGroup, setLastGroup] = useState<number | null>(null);
  const shownGroup = useBrowse((s) => s.filter.face_cluster_id);
  const marked = shownGroup ?? lastGroup;
  const showGroup = useBrowse((s) => s.showGroup);
  const back = useCallback(() => setOpen(null), []);
  const list = useRef<HTMLUListElement>(null);
  const [margin, setMargin] = useState(0);
  const [atLast, setAtLast] = useState(false);
  const [busy, setBusy] = useState<Set<number>>(new Set());
  const answering = useRef<Set<number>>(new Set());
  const root = useRef<HTMLDivElement>(null);
  // A group that left the list (named, left out) or an opened group that was closed: keep the keyboard focus in the list.
  const [pending, setPending] = useState<{ id: number; index: number } | null>(null);
  const hint = useNoHint();
  const hintAtStart = useRef(hint.show);
  const items = useMemo(() => groups.items ?? [], [groups.items]);

  // Suggestions arrive in the background: read the loaded groups again, in place (at most every few seconds).
  const first = useRef(true);
  const { refresh, resync } = groups;
  const lastRefresh = useRef(0);
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    const wait = REFRESH_EVERY_MS - (Date.now() - lastRefresh.current);
    if (wait <= 0) {
      lastRefresh.current = Date.now();
      void refresh();
    } else if (!refreshTimer.current) {
      refreshTimer.current = setTimeout(() => {
        refreshTimer.current = null;
        lastRefresh.current = Date.now();
        void refresh();
      }, wait);
    }
  }, [suggestionsEpoch, refresh]);
  useEffect(
    () => () => {
      if (refreshTimer.current) clearTimeout(refreshTimer.current);
    },
    [],
  );

  // Answering several groups at once. The selection keeps the person seen at the time of ticking.
  const [selecting, setSelecting] = useState(false);
  const [selection, setSelection] = useState<ReadonlyMap<number, GroupPick>>(() => new Map());
  const [run, setRun] = useState<{ action: 'confirm' | 'reject' | 'ignore'; done: number; total: number; stopping: boolean } | null>(null);
  const [confirm, setConfirm] = useState<{ action: 'confirm' | 'reject' | 'ignore'; items: BulkItem[] } | null>(null);
  const [message, setMessage] = useState('');
  const [loadingSelection, setLoadingSelection] = useState(false);
  const anchor = useRef<number | null>(null);
  const running = useRef(false);
  const stopRequested = useRef(false);
  const unmounted = useRef(false);
  const itemsRef = useRef(items);
  itemsRef.current = items;
  const epochRef = useRef(epoch);
  epochRef.current = epoch;
  const selectionRef = useRef(selection);
  selectionRef.current = selection;
  const selectButton = useRef<HTMLButtonElement>(null);
  const stopButton = useRef<HTMLButtonElement>(null);
  const locked = run !== null;
  // Leaving the view during a run: the request in flight finishes, then the run stops.
  useEffect(() => {
    unmounted.current = false;
    return () => {
      unmounted.current = true;
      stopRequested.current = true;
    };
  }, []);
  // Reconnect or resync: the list is read again in place, and every selected group is looked for through the
  // list. Until that worked, the selection is not trusted: nothing is sent, and the check is repeated.
  const syncSeen = useRef({ sync: syncEpoch, replaced: epoch });
  const [unverified, setUnverified] = useState(false);
  const [verifyTry, setVerifyTry] = useState(0);
  const offlineNote = useRef(false);
  useEffect(() => {
    const was = syncSeen.current;
    syncSeen.current = { sync: syncEpoch, replaced: epoch };
    if (was.sync === syncEpoch || was.replaced !== epoch) return;
    setUnverified(true);
    setVerifyTry((n) => n + 1);
    // The connection is back: the note that it was lost is out of date.
    if (offlineNote.current) {
      offlineNote.current = false;
      const n = selectionRef.current.size;
      setMessage(n > 0 ? t('groupsReconnected', { groups: groupsText(n) }) : '');
    }
  }, [syncEpoch, epoch]);
  useEffect(() => {
    if (!unverified || run) return;
    let alive = true;
    let timer: ReturnType<typeof setTimeout> | null = null;
    void (async () => {
      const ids = [...selectionRef.current.keys()];
      const got = await resync(ids);
      if (!alive || unmounted.current) return;
      if (!got) {
        if (selectionRef.current.size === 0 && itemsRef.current.length === 0) {
          setUnverified(false);
          return;
        }
        // The server may still be starting, or another read was in the way: try again.
        timer = setTimeout(() => setVerifyTry((n) => n + 1), VERIFY_RETRY_MS);
        return;
      }
      const now = [...selectionRef.current.keys()];
      const have = new Set(got.items.map((g) => g.id));
      if (!got.ended && now.some((id) => !have.has(id))) {
        // Groups ticked meanwhile were not looked for: read again with them.
        setVerifyTry((n) => n + 1);
        return;
      }
      const rec = reconcile(selectionRef.current, got.items, true);
      if (rec.dropped.length > 0) {
        setSelection(rec.selection);
        setMessage(t('groupsResyncDropped', { groups: groupsText(rec.dropped.length) }));
      }
      setUnverified(false);
    })();
    return () => {
      alive = false;
      if (timer) clearTimeout(timer);
    };
  }, [unverified, verifyTry, run, resync]);

  // A group whose suggestion is no longer the one seen is deselected (not while a run is on: the run checks each group itself).
  useEffect(() => {
    if (run || !groups.items || selection.size === 0) return;
    const r = reconcile(selection, groups.items, !groups.hasMore);
    if (r.dropped.length > 0) {
      setSelection(r.selection);
      setMessage(t('groupsDeselected', { groups: groupsText(r.dropped.length) }));
    }
  }, [run, groups.items, groups.hasMore, selection]);
  // The dialog shows, and sends, only what is still selected with the same person.
  const liveItems = useMemo(() => (confirm ? confirm.items.filter((i) => selection.get(i.id)?.personId === i.personId) : []), [confirm, selection]);
  useEffect(() => {
    if (confirm && liveItems.length === 0) setConfirm(null);
  }, [confirm, liveItems]);
  // The select bar stays at the top of the panel; the list keeps its rows clear of it.
  const barRef = useRef<HTMLDivElement>(null);
  const [barHeight, setBarHeight] = useState(0);
  const wasRunning = useRef(false);
  useEffect(() => {
    // No scrolling: the toggle sits at the top of the list and focusing it would jump there.
    if (run && !wasRunning.current) stopButton.current?.focus({ preventScroll: true });
    else if (!run && wasRunning.current) selectButton.current?.focus({ preventScroll: true });
    wasRunning.current = run !== null;
  }, [run]);

  const forget = (id: number) =>
    setSelection((prev) => {
      if (!prev.has(id)) return prev;
      const next = new Map(prev);
      next.delete(id);
      return next;
    });
  function togglePick(g: FaceCluster, range: boolean) {
    if (running.current) return;
    const from = anchor.current;
    anchor.current = g.id;
    setSelection((prev) => {
      const next = new Map(prev);
      if (range && from !== null) {
        for (const x of pickRange(itemsRef.current, from, g.id)) next.set(x.id, pickOf(x));
      } else if (next.has(g.id)) next.delete(g.id);
      else next.set(g.id, pickOf(g));
      return next;
    });
    setMessage('');
  }
  /** Tick every group that is loaded, with or without a suggested name. */
  function selectAllShown() {
    if (running.current) return;
    setSelection((prev) => {
      const next = new Map(prev);
      for (const g of itemsRef.current) next.set(g.id, pickOf(g));
      return next;
    });
    setMessage('');
  }
  async function selectAllSuggested() {
    if (running.current || loadingSelection) return;
    setLoadingSelection(true);
    try {
      const all = await groups.loadSuggested();
      if (!all || unmounted.current) return;
      setSelection((prev) => {
        const next = new Map(prev);
        for (const g of leadingSuggested(all)) next.set(g.id, pickOf(g));
        return next;
      });
      setMessage('');
    } finally {
      if (!unmounted.current) setLoadingSelection(false);
    }
  }
  /** Select the suggested groups with a strong match and show what would be named; the person confirms in the summary. */
  async function acceptStrong() {
    if (running.current || loadingSelection) return;
    setLoadingSelection(true);
    try {
      const all = await groups.loadSuggested();
      if (!all || unmounted.current) return;
      const strong = strongMatches(all);
      if (strong.length === 0) {
        setSelecting(true);
        setMessage(t('groupsNoStrong'));
        return;
      }
      const picks = new Map(strong.map((g) => [g.id, pickOf(g)] as const));
      setSelecting(true);
      setSelection(picks);
      setMessage('');
      setConfirm({ action: 'confirm', items: [...picks].map(([id, p]) => ({ id, ...p })) });
    } finally {
      if (!unmounted.current) setLoadingSelection(false);
    }
  }
  function leaveSelecting() {
    if (running.current) return;
    setSelecting(false);
    setSelection(new Map());
    setMessage('');
    anchor.current = null;
  }
  function askConfirm(action: 'confirm' | 'reject' | 'ignore') {
    if (running.current || selection.size === 0) return;
    const order = new Map(itemsRef.current.map((g, i) => [g.id, i]));
    // Naming and saying no act on the ticked groups that have a suggested name; Unknown people on every ticked group.
    const list = [...selection]
      .map(([id, p]) => ({ id, ...p }))
      .filter((i) => action === 'ignore' || i.personId !== null)
      .sort((a, b) => (order.get(a.id) ?? Infinity) - (order.get(b.id) ?? Infinity) || a.id - b.id);
    if (list.length === 0) return;
    setConfirm({ action, items: list });
  }
  async function startRun(action: 'confirm' | 'reject' | 'ignore', list: BulkItem[]) {
    if (running.current) return;
    // Only what is still selected with the same person, as of now.
    list = list.filter((i) => selectionRef.current.get(i.id)?.personId === i.personId);
    if (list.length === 0) {
      setConfirm(null);
      return;
    }
    running.current = true;
    stopRequested.current = false;
    setConfirm(null);
    setMessage('');
    setRun({ action, done: 0, total: list.length, stopping: false });
    const startEpoch = epochRef.current;
    let result: BulkResult | null = null;
    try {
      result = await runBulk(list, {
        action,
        send: async (item) => {
          const r = await sendGroupDecision(item.id, action, action === 'ignore' ? undefined : (item.personId ?? undefined), [], true);
          return r ? { changed: r.changed, skipped: r.skipped } : null;
        },
        suggestedNow: (id) => {
          const g = itemsRef.current.find((x) => x.id === id);
          return g ? (g.suggestion?.person_id ?? null) : undefined;
        },
        replaced: () => epochRef.current !== startEpoch,
        stopRequested: () => stopRequested.current,
        onProgress: (done, total) => {
          if (!unmounted.current) setRun((r) => (r ? { ...r, done, total } : r));
        },
      });
      if (action === 'reject' && result.done.length > 0) hint.seen();
      if (action === 'confirm' && result.done.length > 0) onNamed();
      if (unmounted.current) {
        toast(bulkResultText(action, result, true));
        return;
      }
      const settled = new Set([...result.done, ...result.gone, ...result.changed]);
      // Groups answered, gone or skipped leave the selection (a rejected group comes back unselected); failed ones stay.
      setSelection((prev) => {
        if (result!.stopped === 'replaced') return new Map();
        const next = new Map(prev);
        for (const id of settled) next.delete(id);
        return next;
      });
      offlineNote.current = result.stopped === 'offline';
      setMessage(bulkResultText(action, result));
      if (result.stopped !== 'replaced') await groups.refresh();
    } finally {
      running.current = false;
      if (!unmounted.current) setRun(null);
    }
  }

  // The sample face size; Ctrl+wheel over the list changes it and keeps the group under the pointer in place.
  const faceSize = useFaceSize((s) => s.list);
  const wheelCarry = useRef(0);
  const wheelAnchor = useRef<{ index: number; offset: number } | null>(null);
  // What a real row holds beyond the card (a suggestion bar, a heading), averaged over the rows drawn; it makes the estimate close to real.
  const rowExtra = useRef(0);
  const [listWidth, setListWidth] = useState(0);
  useEffect(() => {
    const el = list.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => setListWidth(Math.round(el.getBoundingClientRect().width)));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  function onListWheel(e: React.WheelEvent) {
    if (!e.ctrlKey) return;
    const next = wheelSize(LIST_FACE, faceSize, e.deltaY, wheelCarry.current);
    wheelCarry.current = next.carry;
    if (next.size === faceSize) return;
    const row = (e.target as HTMLElement).closest<HTMLElement>('[data-index]');
    const box = list.current ? scrollBox(list.current) : null;
    wheelAnchor.current =
      row && box && list.current
        ? { index: Number(row.dataset['index']), offset: row.getBoundingClientRect().top - box.getBoundingClientRect().top }
        : null;
    const drawn = [...(list.current?.querySelectorAll<HTMLElement>('[data-index]') ?? [])].map((li) => li.getBoundingClientRect().height).filter((h) => h > 0);
    if (drawn.length) rowExtra.current = Math.max(0, Math.round(drawn.reduce((a, b) => a + b, 0) / drawn.length - groupRowHeight(faceSize)));
    useFaceSize.getState().setList(next.size);
  }

  // Only the groups in view are drawn: with over a thousand groups the list must stay light.
  const scroller = useCallback(() => (list.current?.closest('.panel') as HTMLElement | null) ?? list.current?.parentElement ?? null, []);
  const virtual = useVirtualizer({
    count: items.length,
    getScrollElement: scroller,
    estimateSize: () => groupRowHeight(faceSize) + rowExtra.current,
    overscan: 8,
    scrollMargin: margin,
    scrollPaddingStart: barHeight > 0 ? barHeight + 8 : 0,
    getItemKey: (i) => items[i]?.id ?? i,
    measureElement: (el) => Math.round(el.getBoundingClientRect().height) || groupRowHeight(faceSize),
    initialRect: { width: 300, height: 800 },
    // Without a layout (a test, a hidden panel) a window of 800 px is assumed.
    observeElementRect: (instance, cb) => {
      if (typeof ResizeObserver === 'undefined') {
        cb({ width: 300, height: 800 });
        return () => undefined;
      }
      return observeElementRect(instance, (r) => cb(r.height > 0 ? r : { width: 300, height: 800 }));
    },
  });
  // A new face size: forget the measured heights (the rows are measured again as they are drawn) and put the
  // group that was under the pointer back at the same place.
  useLayoutEffect(() => {
    virtual.measure();
    const a = wheelAnchor.current;
    wheelAnchor.current = null;
    const el = list.current;
    const box = el ? scrollBox(el) : null;
    if (!a || !el || !box) return;
    const put = () => {
      const li = el.querySelector<HTMLElement>(`[data-index="${a.index}"]`);
      if (li) {
        // The row is drawn: its real place decides.
        box.scrollTop += li.getBoundingClientRect().top - box.getBoundingClientRect().top - a.offset;
      } else {
        virtual.getTotalSize();
        const m = virtual.measurementsCache[a.index];
        if (m) box.scrollTop = el.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop + (m.start - virtual.options.scrollMargin) - a.offset;
      }
    };
    put();
    // Rows are measured and the list's height follows over the next frames; correct each time.
    requestAnimationFrame(() => {
      put();
      requestAnimationFrame(() => {
        put();
        requestAnimationFrame(put);
      });
    });
    // Only a new face size should trigger this.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [faceSize]);
  // What can change the height of what sits above the list. A pure scroll re-render changes none of these, so it
  // reads no layout (the offset is measured against the scroll position, so scrolling does not move it).
  const aboveKey = `${open ? 1 : 0}|${selecting ? 1 : 0}|${selection.size}|${message}|${run ? 1 : 0}|${confirm ? 1 : 0}|${unverified ? 1 : 0}|${hint.show ? 1 : 0}|${items.length}|${groups.progress ?? ''}|${groups.hasMore ? 1 : 0}|${groups.loading ? 1 : 0}`;
  useLayoutEffect(() => {
    const el = list.current;
    const box = scroller();
    if (!el || !box) return;
    const m = Math.round(el.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop);
    if (m !== margin) setMargin(m);
    const h = barRef.current ? Math.round(barRef.current.getBoundingClientRect().height) : 0;
    if (h !== barHeight) setBarHeight(h);
  }, [aboveKey, margin, barHeight, scroller]);

  // The one mechanism that keeps the user's place: the first visible group stays where it is when the list changes
  // (a group named or sorted away, more groups appended) or when something above the list changes height (the select
  // bar, a message). The group held on to is one that still stands near its old place, never one sorted elsewhere.
  const anchorRec = useRef<{ ids: number[]; delta: number; top: number } | null>(null);
  // After a list change at the top, the position is held at 0 for a few frames (the browser or the virtual list may add to it).
  const pinFrames = useRef(0);
  const prevItems = useRef(items);
  useEffect(() => {
    const box = scroller();
    if (!box) return;
    const stop = () => {
      pinFrames.current = 0;
    };
    const events = ['wheel', 'touchstart', 'pointerdown', 'keydown'] as const;
    events.forEach((e) => box.addEventListener(e, stop, { passive: true }));
    return () => events.forEach((e) => box.removeEventListener(e, stop));
  }, [scroller]);
  const prevMargin = useRef(margin);
  useLayoutEffect(() => {
    const box = scroller();
    if (!list.current || !box) {
      anchorRec.current = null;
      prevItems.current = items;
      prevMargin.current = margin;
      return;
    }
    const rec = anchorRec.current;
    const itemsChanged = prevItems.current !== items;
    const moved = prevMargin.current !== margin && box.scrollTop > 0;
    if ((itemsChanged || moved) && rec) {
      const id = pickAnchor(rec.ids, items.map((g) => g.id));
      const idx = id === null ? -1 : items.findIndex((g) => g.id === id);
      const m = idx >= 0 ? virtual.measurementsCache[idx] : undefined;
      const anchored = m ? Math.max(0, Math.round(m.start - rec.delta)) : null;
      const target = scrollTargetAfterChange(rec.top, box.scrollTop, anchored);
      if (target !== null) box.scrollTop = target;
      if (rec.top <= 1 && itemsChanged) {
        pinFrames.current = 3;
        const step = () => {
          if (pinFrames.current <= 0) return;
          pinFrames.current -= 1;
          if (box.scrollTop !== 0) box.scrollTop = 0;
          requestAnimationFrame(step);
        };
        requestAnimationFrame(step);
      }
    }
    prevItems.current = items;
    prevMargin.current = margin;
    const pad = barHeight > 0 ? barHeight + 8 : 0;
    const first = virtual.getVirtualItems().find((v) => v.end > box.scrollTop + pad);
    anchorRec.current = first ? { ids: items.slice(first.index, first.index + 6).map((g) => g.id), delta: first.start - box.scrollTop, top: box.scrollTop } : null;
  });

  /** Focus a card that is already drawn without scrolling; it is scrolled into view only if it is not visible. */
  const focusInPlace = useCallback(
    (id: number): boolean => {
      const card = list.current?.querySelector<HTMLButtonElement>(`[data-cluster-id="${id}"]`);
      if (!card) return false;
      card.focus({ preventScroll: true });
      const box = scroller();
      if (box) {
        const a = card.getBoundingClientRect();
        const b = box.getBoundingClientRect();
        const pad = barHeight > 0 ? barHeight + 8 : 0;
        if (a.top < b.top + pad || a.bottom > b.bottom) card.scrollIntoView?.({ block: 'nearest' });
      }
      return true;
    },
    [scroller, barHeight],
  );
  const goTo = useCallback(
    (index: number, align: 'start' | 'end' | 'auto') => {
      const g = items[index];
      if (!g) return;
      virtual.scrollToIndex(index, { align });
      focusGroup(list.current, g.id);
    },
    [items, virtual],
  );
  useEffect(() => {
    if (!pending || open || groups.loading) return;
    setPending(null);
    const active = document.activeElement;
    if (active && active !== document.body && root.current?.contains(active)) return;
    // The group is still about where it was: back to it. Gone or sorted away: whatever stands there now (the last one when it was the last).
    const at = focusIndexAfter(pending.id, pending.index, items.map((g) => g.id));
    const target = at >= 0 ? items[at] : undefined;
    if (target && focusInPlace(target.id)) return;
    if (at < 0) {
      list.current?.focus();
      return;
    }
    // Not drawn yet. If the list's own positions put it in view, wait for it to be drawn: scrolling to it now would race with
    // the position kept by the anchor. Only a card out of view is scrolled to.
    const box = scroller();
    const m = virtual.measurementsCache[at];
    const inView = !!(box && m && rowInView(m.start, m.end, box.scrollTop, box.clientHeight || 800, barHeight > 0 ? barHeight + 8 : 0));
    if (!inView) {
      goTo(at, 'auto');
      return;
    }
    let tries = 8;
    const wait = () => {
      if (target && focusInPlace(target.id)) return;
      if (--tries > 0) requestAnimationFrame(wait);
      else goTo(at, 'auto');
    };
    requestAnimationFrame(wait);
  }, [pending, open, groups.loading, items, goTo, focusInPlace, scroller, virtual, barHeight]);
  // Appending groups must neither scroll nor drop the keyboard focus on the page: the button keeps it; if it is gone, the list gets it.
  const afterLoad = useRef(false);
  useEffect(() => {
    if (groups.loading || !afterLoad.current) return;
    afterLoad.current = false;
    const active = document.activeElement;
    if (!active || active === document.body) list.current?.focus({ preventScroll: true });
  }, [groups.loading]);
  const [jump, setJump] = useState<'last' | 'first' | null>(null);
  useEffect(() => {
    if (!jump || open) return;
    goTo(jump === 'last' ? items.length - 1 : 0, jump === 'last' ? 'end' : 'start');
    setJump(null);
  }, [jump, open, goTo, items.length]);
  async function loadLast() {
    if (await groups.loadAll()) {
      setAtLast(true);
      setJump('last');
    }
  }
  // A new grouping makes any open group's ID invalid.
  const firstEpoch = useRef(true);
  useEffect(() => {
    if (firstEpoch.current) {
      firstEpoch.current = false;
      return;
    }
    setOpen(null);
    // Every group ID known before is invalid now, also in an open confirmation.
    setConfirm(null);
    anchor.current = null;
    if (selectionRef.current.size > 0 || running.current) {
      setSelection(new Map());
      setMessage(t('groupsReplacedSelection'));
    }
  }, [epoch]);

  const openGroup = (g: FaceCluster) => {
    setPending(null);
    setLastGroup(g.id);
    setOpen({ id: g.id, count: g.face_count, photos: g.photo_count });
  };

  async function answer(g: FaceCluster, action: 'confirm' | 'reject') {
    const sug = g.suggestion;
    // A ref, not only state: two very fast clicks come before the state is drawn.
    if (!sug || busy.has(g.id) || answering.current.has(g.id) || running.current) return;
    answering.current.add(g.id);
    setBusy((b) => new Set(b).add(g.id));
    try {
      const result = await sendGroupDecision(g.id, action, sug.person_id);
      forget(g.id);
      if (action === 'reject') hint.seen();
      else if (result) {
        namedToast(result.changed, sug.person_name);
        onNamed();
      }
      const index = items.findIndex((x) => x.id === g.id);
      if (!result) groups.reload();
      else await groups.refresh();
      setPending({ id: g.id, index });
    } catch (e) {
      toastError(errorMessage(e));
    } finally {
      answering.current.delete(g.id);
      setBusy((b) => {
        const next = new Set(b);
        next.delete(g.id);
        return next;
      });
    }
  }

  const menu = (g: FaceCluster): MenuItem[] => [
    { id: 'group-show', label: t('peopleShowPhotosN', { count: g.photo_count }), disabled: g.photo_count === 0, onSelect: () => showGroup(g.id, g.face_count) },
    { id: 'group-open', label: t('peopleOpenItem'), onSelect: () => openGroup(g) },
  ];
  const live = useRef<GroupActs | null>(null);
  live.current = { open: openGroup, menu, goTo, answer, togglePick };
  const acts = useMemo<GroupActs>(
    () => ({
      open: (g) => live.current!.open(g),
      menu: (g) => live.current!.menu(g),
      goTo: (i, a) => live.current!.goTo(i, a),
      answer: (g, a) => live.current!.answer(g, a),
      togglePick: (g, r) => live.current!.togglePick(g, r),
    }),
    [],
  );
  if (open) {
    const current = items.find((g) => g.id === open.id);
    return (
      <GroupDetail
        id={open.id}
        count={current?.face_count ?? open.count}
        photos={current?.photo_count ?? open.photos}
        suggestion={current?.suggestion ?? null}
        onBack={() => {
          setPending({ id: open.id, index: Math.max(0, items.findIndex((g) => g.id === open.id)) });
          back();
        }}
        onChanged={() => {
          forget(open.id);
          // With groups ticked, read the loaded groups again in place: starting over would lose the ones further down.
          if (selectionRef.current.size > 0) void groups.refresh();
          else groups.reload();
          onNamed();
        }}
        onRefresh={() => {
          forget(open.id);
          void groups.refresh();
        }}
      />
    );
  }
  const anySuggestion = items.some((g) => g.suggestion);
  const leadingCount = leadingSuggested(items).length;
  // The server's total for the heading when it sent one; the loaded groups are only a part of it.
  const suggestedCount = groups.suggestedTotal ?? leadingCount;
  const summary = confirm ? summarize(new Map(liveItems.map((i) => [i.id, i]))) : null;
  const picked = selection.size;
  const named = [...selection.values()].filter((p) => p.personId !== null).length;
  return (
    // Esc leaves selection mode; the keys of the controls inside are handled by the controls.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div
      className="groups-root"
      data-testid="groups-view"
      ref={root}
      style={{ '--bar-h': `${barHeight > 0 ? barHeight + 8 : 0}px` } as React.CSSProperties}
      onKeyDown={(e) => {
        if (e.key === 'Escape' && selecting && !confirm && !running.current && !e.defaultPrevented && useNav.getState().viewerId === null) {
          e.preventDefault();
          e.stopPropagation();
          leaveSelecting();
          selectButton.current?.focus({ preventScroll: true });
        }
      }}
    >
      {groups.items?.length === 0 && <p className="hint">{t('groupsNone')}</p>}
      {anySuggestion && (hint.show || hintAtStart.current) && (
        // Hidden, not removed, after the first No: the list below must not move up.
        <p className="hint" data-testid="group-no-hint" style={hint.show ? undefined : { visibility: 'hidden' }} aria-hidden={hint.show ? undefined : true}>
          {t('groupSuggestNoHint')}
        </p>
      )}
      {anySuggestion && !selecting && (
        <button type="button" data-testid="groups-accept-strong" title={t('groupsAcceptStrongHint')} disabled={locked || loadingSelection} onClick={() => void acceptStrong()}>
          {t('groupsAcceptStrong')}
        </button>
      )}
      {items.length > 0 && (
        <button
          type="button"
          data-testid="groups-select"
          ref={selectButton}
          aria-pressed={selecting}
          disabled={locked}
          onClick={() => (selecting ? leaveSelecting() : setSelecting(true))}
        >
          {selecting ? t('groupsSelectDone') : t('groupsSelectMode')}
        </button>
      )}
      {selecting && (
        <>
        <p className="hint" data-testid="groups-select-hint">{t('groupsSelectHint')}</p>
        <div className="choose-bar groups-bar" ref={barRef} role="group" aria-label={t('groupsSelectBar')} data-testid="groups-select-bar">
          <div className="row wrap">
            <strong aria-live="polite" data-testid="groups-selected-count">
              {t('groupsSelectedCount', { count: picked })}
            </strong>
            <button type="button" data-testid="groups-select-shown" disabled={locked || items.length === 0} onClick={selectAllShown}>
              {t('groupsSelectAllShown')}
            </button>
            <button type="button" data-testid="groups-select-all" disabled={locked || loadingSelection} onClick={() => void selectAllSuggested()}>
              {t('groupsSelectAll')}
            </button>
            <button type="button" data-testid="groups-select-clear" disabled={locked || picked === 0} onClick={() => { setSelection(new Map()); setMessage(''); anchor.current = null; }}>
              {t('groupsSelectClear')}
            </button>
          </div>
          {/* Both rows share one cell: the bar keeps its height when a run starts and ends. */}
          <div className="groups-actions">
            {run && (
            <div className="row wrap" data-testid="groups-run">
              <span role="status" aria-live="polite" data-testid="groups-run-progress">
                {run.total === 1 ? t('groupsRunProgressOne', { done: run.done }) : t('groupsRunProgress', { done: run.done, total: run.total })}
                {run.stopping ? ` ${t('groupsRunStopping')}` : ''}
              </span>
              <button
                type="button"
                data-testid="groups-run-stop"
                ref={stopButton}
                disabled={run.stopping}
                onClick={() => {
                  stopRequested.current = true;
                  setRun((r) => (r ? { ...r, stopping: true } : r));
                }}
              >
                {t('groupsStop')}
              </button>
            </div>
            )}
            <div className="groups-actions-buttons" style={run ? { visibility: 'hidden' } : undefined} aria-hidden={run ? true : undefined}>
          <div className="row wrap">
            <button type="button" className="primary" data-testid="groups-accept" tabIndex={run ? -1 : undefined} disabled={locked || unverified || named === 0} onClick={() => askConfirm('confirm')}>
              {t('groupsAccept', { count: named })}
            </button>
            <button type="button" data-testid="groups-reject" disabled={locked || unverified || named === 0} onClick={() => askConfirm('reject')}>
              {t('groupsReject', { count: named })}
            </button>
            <button type="button" data-testid="groups-unknown" disabled={locked || unverified || picked === 0} onClick={() => askConfirm('ignore')}>
              {t('groupsUnknown', { count: picked })}
            </button>
          </div>
            </div>
          </div>
          <p className="groups-message" role="status" aria-live="polite" data-testid="groups-message">
            {message || (unverified && picked > 0 ? t('groupsVerifying') : '')}
          </p>
        </div>
        </>
      )}
      <ul className="plain group-list virtual" ref={list} aria-label={t('groupsList')} tabIndex={-1} onWheel={onListWheel} style={{ blockSize: virtual.getTotalSize(), '--group-face': `${faceSize}px` } as React.CSSProperties}>
        {virtual.getVirtualItems().map((row) => {
          const g = items[row.index];
          if (!g) return null;
          const heading = row.index === 0 && g.suggestion ? t('groupsHeadingSuggested', { count: suggestedCount }) : row.index > 0 && leadingCount > 0 && row.index === leadingCount ? t('groupsHeadingUnnamed') : null;
          return (
            <GroupRow
              key={g.id}
              g={g}
              heading={heading}
              index={row.index}
              total={items.length}
              top={row.start - virtual.options.scrollMargin}
              measure={virtual.measureElement}
              current={g.id === marked}
              shown={g.id === shownGroup}
              locked={locked}
              busy={busy.has(g.id)}
              selecting={selecting}
              picked={selection.has(g.id)}
              acts={acts}
              samples={sampleCount(listWidth, faceSize, g.sample_face_ids.length)}
            />
          );
        })}
      </ul>
      {groups.progress !== null && (
        <div className="row wrap" data-testid="groups-progress">
          <span role="status" aria-live="polite">
            {t('groupsLoading', { count: groups.progress })}
          </span>
          <button type="button" data-testid="groups-stop" onClick={groups.stop}>
            {t('groupsStop')}
          </button>
        </div>
      )}
      {groups.hasMore && (
        <div className="row wrap">
          <button type="button" data-testid="groups-more" aria-disabled={groups.loading || undefined} onClick={() => {
              if (groups.loading) return;
              afterLoad.current = true;
              groups.loadMore();
            }}>
            {t('groupsLoadMore')}
          </button>
          <button type="button" data-testid="groups-last" aria-disabled={groups.loading || undefined} onClick={() => !groups.loading && void loadLast()}>
            {t('groupsLoadLast')}
          </button>
        </div>
      )}
      {atLast && items.length > 1 && (
        <button type="button" data-testid="groups-first" onClick={() => setJump('first')}>
          ↑ {t('groupsToFirst')}
        </button>
      )}
      {confirm && summary && liveItems.length > 0 && (
        <Dialog title={confirm.action === 'confirm' ? t('groupsAcceptTitle') : confirm.action === 'ignore' ? t('groupsUnknownTitle') : t('groupsRejectTitle')} onClose={() => setConfirm(null)}>
          <ul className="plain" data-testid="groups-confirm-lines">
            {confirm.action !== 'ignore' && summary.people.map((p) => (
              <li key={p.personId} dir="ltr">
                {t('groupsConfirmLine', { name: iso(p.name), groups: groupsText(p.groups), faces: facesText(p.faces) })}
              </li>
            ))}
          </ul>
          <p>
            <strong data-testid="groups-confirm-total">{t('groupsConfirmTotal', { groups: groupsText(summary.groups), faces: facesText(summary.faces) })}</strong>
          </p>
          {confirm.action !== 'ignore' && selection.size > liveItems.length && (
            <p className="hint" data-testid="groups-confirm-skipped">
              {t('groupsSkippedNoName', { groups: groupsText(selection.size - liveItems.length) })}
            </p>
          )}
          <p className="hint" data-testid="groups-confirm-note">
            {confirm.action === 'confirm' ? t('groupsAcceptNote') : confirm.action === 'ignore' ? t('groupsUnknownNote') : t('groupsRejectNote')}
          </p>
          <div className="row end">
            <button type="button" data-autofocus data-testid="groups-confirm-cancel" onClick={() => setConfirm(null)}>
              {t('cancel')}
            </button>
            <button type="button" className="primary" data-testid="groups-confirm-go" disabled={unverified} onClick={() => void startRun(confirm.action, liveItems)}>
              {confirm.action === 'confirm' ? t('groupsAcceptDo') : confirm.action === 'ignore' ? t('groupsUnknownDo') : t('groupsRejectDo')}
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}

// ---- people --------------------------------------------------------------------------------

function PersonDetail({ person, onBack, onChanged }: { person: Person; onBack: () => void; onChanged: () => void }) {
  const me = useSession((s) => s.user);
  const epoch = useLive((s) => s.peopleEpoch);
  const showPerson = useBrowse((s) => s.showPerson);
  const confirmed = useFaces({ person_id: person.id, status: 'confirmed' }, epoch);
  const suggested = useFaces({ person_id: person.id, status: 'suggested' }, epoch);
  const [dialog, setDialog] = useState<'rename' | 'remove' | 'merge' | null>(null);
  const [mergeInto, setMergeInto] = useState<Person | null>(null);
  const personScope = useMemo<RevealScope>(() => ({ person: person.id }), [person.id]);

  async function rename(name: string) {
    await call(api.PATCH('/people/{id}', { params: { path: { id: person.id } }, body: { revision: person.revision, name } }));
    onChanged();
  }
  async function remove() {
    try {
      await call(api.DELETE('/people/{id}', { params: { path: { id: person.id }, query: { revision: person.revision } } }));
      onChanged();
      onBack();
    } catch (e) {
      toastError(errorMessage(e));
      if (e instanceof ApiError && (e.code === 'revision_conflict' || e.code === 'person_merged')) onChanged();
    }
    setDialog(null);
  }
  async function merge(into: Person) {
    try {
      await call(api.POST('/people/{id}/merge', { params: { path: { id: person.id } }, body: { revision: person.revision, into_person_id: into.id, into_revision: into.revision } }));
      onChanged();
      onBack();
    } catch (e) {
      toastError(errorMessage(e));
      if (e instanceof ApiError && (e.code === 'revision_conflict' || e.code === 'person_merged')) onChanged();
    }
    setMergeInto(null);
  }
  async function unname(face: Face) {
    try {
      report(await decideFaces([face], 'clear'));
    } catch (e) {
      toastError(errorMessage(e));
    }
    confirmed.reload();
    onChanged();
  }

  return (
    <div data-testid="person-detail">
      <div className="row">
        <button type="button" onClick={onBack}>
          ← {t('peopleBack')}
        </button>
      </div>
      <h3 dir="auto" className="person-title">
        {person.name}
      </h3>
      <p className="meta" data-testid="person-counts" dir="auto">
        <PersonCountLinks person={person} />
      </p>
      <div className="row wrap">
        <button type="button" className="primary" data-testid="person-show" disabled={person.photo_count === 0 && (person.video_count ?? 0) === 0} onClick={() => showPerson(person.id)}>
          {t('peopleShowPhotosN', { count: person.photo_count + (person.video_count ?? 0) })}
        </button>
        <button type="button" data-testid="person-rename" onClick={() => setDialog('rename')}>
          {t('peopleRename')}
        </button>
        {canMergePeople(me) && (
          <button type="button" data-testid="person-merge" onClick={() => setDialog('merge')}>
            {t('peopleMerge')}
          </button>
        )}
        <button type="button" className="danger" data-testid="person-remove" onClick={() => setDialog('remove')}>
          {t('peopleRemove')}
        </button>
      </div>
      {suggested.items.length > 0 && (
        <>
          <h4>{t('peopleSuggestedFaces')}</h4>
          <SuggestedFaces faces={suggested} onChanged={() => { suggested.reload(); confirmed.reload(); onChanged(); }} />
        </>
      )}
      <h4>{t('peopleConfirmedFaces')}</h4>
      <FaceGrid faces={confirmed.items} loading={confirmed.loading} hasMore={confirmed.hasMore} loadMore={confirmed.loadMore} scope={personScope}>
        {(f, i) => (
          <>
            <FacePick face={f} index={i} />
            <span className="face-actions">
              <button type="button" className="link" data-testid="face-clear" aria-label={`${t('faceClear')} (${t('faceCrop', { n: i + 1 })})`} onClick={() => void unname(f)}>
                {t('faceClear')}
              </button>
            </span>
          </>
        )}
      </FaceGrid>
      {dialog === 'rename' && <NameDialog title={t('peopleRename')} initial={person.name} onClose={() => setDialog(null)} onSave={rename} />}
      {dialog === 'remove' && (
        <Dialog title={t('peopleRemoveTitle', { name: person.name })} onClose={() => setDialog(null)}>
          <p dir="auto">{t('peopleRemoveConfirm', { name: person.name })}</p>
          <div className="row end">
            <button type="button" onClick={() => setDialog(null)}>
              {t('cancel')}
            </button>
            <button type="button" className="danger" data-autofocus data-testid="person-remove-confirm" onClick={() => void remove()}>
              {t('peopleRemove')}
            </button>
          </div>
        </Dialog>
      )}
      {dialog === 'merge' && canMergePeople(me) && (
        <PersonPicker
          title={t('peopleMergeTitle', { name: person.name })}
          exclude={person.id}
          allowCreate={false}
          onPick={(p) => {
            setMergeInto(p);
          }}
          onClose={() => setDialog(null)}
        />
      )}
      {mergeInto && (
        <Dialog title={t('peopleMergeTitle', { name: person.name })} onClose={() => setMergeInto(null)}>
          <p dir="auto">{t('peopleMergeConfirm', { from: person.name, into: mergeInto.name })}</p>
          <div className="row end">
            <button type="button" onClick={() => setMergeInto(null)}>
              {t('cancel')}
            </button>
            <button type="button" className="danger" data-autofocus data-testid="person-merge-confirm" onClick={() => void merge(mergeInto)}>
              {t('peopleMergeDo')}
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}

export const PEOPLE_RELOAD_QUIET_MS = 400;

function PeopleList({ onOpen, onOpenUnknown, reloadKey, lastId }: { onOpen: (p: Person) => void; onOpenUnknown: () => void; reloadKey: number; lastId: number | null }) {
  // A burst of changes (a suggestion run sends one per person) reloads the list once, after it quiets down.
  const liveEpoch = useLive((s) => s.peopleEpoch);
  const [epoch, setEpoch] = useState(liveEpoch);
  useEffect(() => {
    if (liveEpoch === epoch) return;
    const timer = setTimeout(() => setEpoch(liveEpoch), PEOPLE_RELOAD_QUIET_MS);
    return () => clearTimeout(timer);
  }, [liveEpoch, epoch]);
  const people = useRemote(async (signal) => (await call(api.GET('/people', { signal }))).items, [epoch, reloadKey]);
  const [adding, setAdding] = useState(false);
  const showPerson = useBrowse((s) => s.showPerson);
  const showPeople = useBrowse((s) => s.showPeople);
  const shownIds = useBrowse((s) => s.filter.person_ids);
  const shownOnly = shownIds?.length === 1 ? shownIds[0] : undefined;
  const marked = shownOnly ?? lastId;
  // Choosing several people to see together: for viewing only, it changes no name, face or group.
  const [choosing, setChoosing] = useState(false);
  const [chosen, setChosen] = useState<number[]>([]);
  const toggleButton = useRef<HTMLButtonElement>(null);
  const atLimit = chosen.length >= MAX_TOGETHER;
  const toggle = (id: number) => setChosen((c) => (c.includes(id) ? c.filter((x) => x !== id) : c.length >= MAX_TOGETHER ? c : [...c, id]));
  // A person who was merged or removed in the meantime is no longer chosen.
  useEffect(() => {
    const data = people.data;
    if (data) setChosen((c) => (c.every((id) => data.some((p) => p.id === id)) ? c : c.filter((id) => data.some((p) => p.id === id))));
  }, [people.data]);
  const menu = (p: Person): MenuItem[] => [
    { id: 'person-show', label: t('peopleShowPhotosN', { count: p.photo_count }), disabled: p.photo_count === 0, onSelect: () => showPerson(p.id) },
    { id: 'person-open', label: t('peopleOpenItem'), onSelect: () => onOpen(p) },
  ];
  useEffect(() => {
    people.data?.forEach((p) => personNames.set(p.id, p.name));
  }, [people.data]);
  const sortBy = useUi((s) => s.peopleSort);
  const setSortBy = useUi((s) => s.setPeopleSort);
  const sorted = useMemo(() => (sortBy === 'photos' ? byAppearances(people.data ?? []) : (people.data ?? [])), [people.data, sortBy]);
  // Coming back from a person: the row is easy to find again.
  const lastRow = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (people.data) lastRow.current?.scrollIntoView?.({ block: 'nearest' });
  }, [people.data]);
  return (
    <div data-testid="people-list">
      {!choosing && (
        <button type="button" className="person-row unknown-entry" data-testid="unknown-open" onClick={onOpenUnknown}>
          <span className="face-img ph" aria-hidden="true" />
          <span dir="auto" className="name">
            {t('peopleUnknown')}
          </span>
          <span className="meta">{t('peopleUnknownEntry')}</span>
        </button>
      )}
      {(people.data?.length ?? 0) > 1 && (
        <div role="group" aria-label={t('peopleSortLabel')} className="seg" data-testid="people-sort">
          {(['photos', 'name'] as const).map((k) => (
            <button key={k} type="button" data-testid={`people-sort-${k}`} aria-pressed={sortBy === k} onClick={() => setSortBy(k)}>
              {t(k === 'photos' ? 'peopleSortPhotos' : 'peopleSortName')}
            </button>
          ))}
        </div>
      )}
      <button type="button" data-testid="person-new" onClick={() => setAdding(true)}>
        + {t('peopleNew')}
      </button>
      {people.data === null && people.loading && (
        <p className="hint" role="status" data-testid="people-loading">
          {t('peopleLoading')}
        </p>
      )}
      {people.data?.length === 0 && <p className="hint">{t('peopleNone')}</p>}
      {(people.data?.length ?? 0) > 1 && (
        <button
          type="button"
          data-testid="people-choose"
          ref={toggleButton}
          aria-pressed={choosing}
          onClick={() => {
            setChoosing(!choosing);
            if (choosing) setChosen([]);
          }}
        >
          {choosing ? t('peopleChooseDone') : t('peopleChoose')}
        </button>
      )}
      {choosing && (
        <div className="choose-bar" role="group" aria-label={t('peopleChooseGroup')} data-testid="people-choose-bar">
          <p className="hint">{t('peopleChooseHint')}</p>
          <div className="row wrap">
            <strong aria-live="polite" data-testid="people-chosen-count">
              {t('peopleChosenCount', { count: chosen.length })}
            </strong>
            <button
              type="button"
              className="primary"
              data-testid="people-show-together"
              disabled={chosen.length < 2}
              title={chosen.length < 2 ? t('peopleChooseNeedTwo') : undefined}
              onClick={() => showPeople(chosen)}
            >
              {chosen.length < 2 ? t('peopleShowTogether') : t('peopleShowTogetherN', { count: chosen.length })}
            </button>
            <button type="button" data-testid="people-choose-clear" disabled={chosen.length === 0} onClick={() => { setChosen([]); toggleButton.current?.focus(); }}>
              {t('peopleChooseClear')}
            </button>
          </div>
          {atLimit && <p className="hint" role="status">{t('peopleChosenLimit', { max: MAX_TOGETHER })}</p>}
        </div>
      )}
      <ul className="plain people-rows">
        {sorted.map((p) => (
          <li key={p.id}>
            <button
              type="button"
              ref={p.id === marked ? lastRow : undefined}
              className={`person-row${p.id === marked ? ' current' : ''}`}
              data-testid="person-row"
              data-person-id={p.id}
              data-shown={shownIds?.includes(p.id) ? 'true' : undefined}
              aria-current={!choosing && p.id === marked ? 'true' : undefined}
              role={choosing ? 'checkbox' : undefined}
              aria-checked={choosing ? chosen.includes(p.id) : undefined}
              aria-disabled={choosing && atLimit && !chosen.includes(p.id) ? true : undefined}
              aria-label={choosing ? t('peopleChooseRow', { name: p.name }) : undefined}
              data-chosen={choosing && chosen.includes(p.id) ? 'true' : undefined}
              onClick={() => (choosing ? toggle(p.id) : onOpen(p))}
              onContextMenu={(e) => showMenu(e, menu(p))}
              onKeyDown={(e) => menuKey(e, menu(p))}
            >
              {choosing && <span className="tick" aria-hidden="true">{chosen.includes(p.id) ? '☑' : '☐'}</span>}
              {p.cover_face_id !== null ? <LazyFaceThumb faceId={p.cover_face_id} revision={0} label="" /> : <span className="face-img ph" aria-hidden="true" />}
              <span className="person-text">
                <span dir="auto" className="name">
                  {p.name}
                </span>
                <span className="counts" data-testid="person-video-counts" dir="auto">
                  <PersonCountLinks person={p} disabled={choosing} />
                </span>
              </span>
              <span className="count" title={personCountsText(p)}>
                {p.confirmed_count}
              </span>
              {p.suggested_count > 0 && (
                <span className="badge" title={t('peopleSuggested', { count: p.suggested_count })}>
                  {p.suggested_count}
                </span>
              )}
            </button>
          </li>
        ))}
      </ul>
      {adding && (
        <NameDialog
          title={t('peopleNew')}
          initial=""
          onClose={() => setAdding(false)}
          onSave={async (name) => {
            const p = await call(api.POST('/people', { body: { name } }));
            people.reload();
            onOpen(p);
          }}
        />
      )}
    </div>
  );
}

export function PeoplePanel() {
  const [view, setView] = useState<View>('people');
  const [openId, setOpenId] = useState<number | null>(null);
  const [unknownOpen, setUnknownOpen] = useState(false);
  const [bump, setBump] = useState(0);
  // The person last opened stays marked in the list after going back.
  const [lastId, setLastId] = useState<number | null>(null);
  useEffect(() => {
    if (openId !== null) setLastId(openId);
  }, [openId]);
  // No face is chosen once the list it was in is gone.
  useEffect(() => {
    useFaceFocus.getState().choose(null);
  }, [view, openId, unknownOpen]);
  const epoch = useLive((s) => s.peopleEpoch);
  const person = useRemote(
    async (signal) => (openId === null ? null : await call(api.GET('/people/{id}', { params: { path: { id: openId } }, signal }))),
    [openId, epoch, bump],
  );
  const current = person.data;
  useEffect(() => {
    if (current) personNames.set(current.id, current.name);
  }, [current]);

  // A merged person is replaced by the one they became; a removed person closes the view.
  useEffect(() => {
    if (current && openId !== null && current.id !== openId) setOpenId(current.id);
  }, [current, openId]);
  useEffect(() => {
    if (person.error instanceof ApiError && person.error.status === 404) setOpenId(null);
  }, [person.error]);

  const refs = useRef<Record<string, HTMLButtonElement | null>>({});
  function onKey(e: React.KeyboardEvent, i: number) {
    const rtl = getComputedStyle(e.currentTarget).direction === 'rtl';
    const fwd = rtl ? 'ArrowLeft' : 'ArrowRight';
    const back = rtl ? 'ArrowRight' : 'ArrowLeft';
    let next = i;
    if (e.key === fwd) next = (i + 1) % VIEWS.length;
    else if (e.key === back) next = (i + VIEWS.length - 1) % VIEWS.length;
    else return;
    e.preventDefault();
    setView(VIEWS[next]!);
    setOpenId(null);
    setUnknownOpen(false);
    refs.current[VIEWS[next]!]?.focus();
  }

  return (
    <div className="people-panel" data-testid="people-panel">
      <WorkerNote />
      <div role="group" aria-label={t('peopleViews')} className="seg">
        {VIEWS.map((v, i) => (
          <button
            key={v}
            ref={(el) => {
              refs.current[v] = el;
            }}
            type="button"
            data-testid={`people-view-${v}`}
            aria-pressed={view === v}
            onClick={() => {
              setView(v);
              setOpenId(null);
              setUnknownOpen(false);
            }}
            onKeyDown={(e) => onKey(e, i)}
          >
            {t(VIEW_LABEL[v])}
          </button>
        ))}
      </div>
      {view === 'people' && unknownOpen && <UnknownView onBack={() => setUnknownOpen(false)} />}
      {view === 'people' &&
        !unknownOpen &&
        (openId !== null && current ? (
          <PersonDetail person={current} onBack={() => setOpenId(null)} onChanged={() => setBump((n) => n + 1)} />
        ) : (
          <PeopleList onOpen={(p) => setOpenId(p.id)} onOpenUnknown={() => setUnknownOpen(true)} reloadKey={bump} lastId={lastId} />
        ))}
      {view === 'groups' && <GroupsView onNamed={() => setBump((n) => n + 1)} />}
      {view === 'suggestions' && <SuggestionsView />}
    </div>
  );
}
