import { observeElementRect, useVirtualizer } from '@tanstack/react-virtual';
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';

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
import { t } from '../i18n/strings';
import { iso } from '../lib/peopleText';
import { canMergePeople } from '../lib/permissions';
import { useBrowse } from '../state/browse';
import { useLive } from '../state/events';
import { showMenu, type MenuItem, menuKey } from '../state/contextMenu';
import { beginDecision, endDecision } from '../state/faceGroups';
import { useFaceFocus, useReveal, type RevealScope } from '../state/listNav';
import { useSelection } from '../state/selection';
import { useSession } from '../state/session';
import { toast, toastError } from '../state/toast';
import { Dialog } from './Dialog';
import { LazyFaceThumb, NameDialog, PersonPicker } from './FaceParts';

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

/** Faces matching a query, a page at a time. Cancels stale requests. */
function useFaces(query: FaceQuery, epoch: number) {
  const [items, setItems] = useState<Face[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<unknown>(null);
  const [n, setN] = useState(0);
  const controller = useRef<AbortController | null>(null);
  const qKey = JSON.stringify(query);

  const fetchPage = useCallback(
    (from: string | null, append: boolean) => {
      controller.current?.abort();
      const c = new AbortController();
      controller.current = c;
      setLoading(true);
      call(api.GET('/faces', { params: { query: { ...(JSON.parse(qKey) as FaceQuery), cursor: from ?? undefined, limit: 60 } }, signal: c.signal }))
        .then((page) => {
          setItems((old) => (append ? [...old, ...page.items] : page.items));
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

  useEffect(() => {
    fetchPage(null, false);
    return () => controller.current?.abort();
  }, [fetchPage, epoch, n]);

  const reload = useCallback(() => setN((x) => x + 1), []);
  useAutoRetry(error, loading, reload);
  return { items, loading, error, hasMore: cursor !== null, loadMore: () => cursor && fetchPage(cursor, true), reload };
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
  const thumb = <LazyFaceThumb faceId={face.id} revision={face.revision} label={t('faceCrop', { n: index + 1 })} />;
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
    const go = () => useReveal.getState().reveal(face.asset_id, scope, open);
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

  return (
    <>
      {faces.length === 0 && !loading && <p className="hint">{t('peopleNoFaces')}</p>}
      <PickCtx.Provider value={scope ? { chosenHere } : null}>
        {/* The keys and clicks are handled for the face buttons inside (event delegation). */}
        {/* eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
        <ul ref={list} className="plain face-grid" aria-label={scope ? t('facesLabel') : undefined} onClick={scope ? onClick : undefined} onDoubleClick={scope ? onDoubleClick : undefined} onKeyDown={scope ? onKeyDown : undefined}>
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
      <FacePick face={face} index={index} />
      <span dir="auto" className="face-name">
        {t('faceSuggestedAs', { name })}
      </span>
      <span className="face-actions">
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

function SuggestionsView() {
  const epoch = useLive((s) => s.peopleEpoch);
  const faces = useFaces({ status: 'suggested' }, epoch);
  return (
    <div data-testid="suggestions-view">
      {faces.items.length === 0 && !faces.loading && <p className="hint">{t('suggestionsNone')}</p>}
      <FaceGrid faces={faces.items} loading={faces.loading} hasMore={faces.hasMore} loadMore={faces.loadMore} scope={ALL_SCOPE}>
        {(f, i) => <SuggestionCell face={f} index={i} onDone={faces.reload} />}
      </FaceGrid>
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
async function sendGroupDecision(id: number, action: 'confirm' | 'reject' | 'ignore', personId?: number, exclude: number[] = []) {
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
      if (action === 'confirm' && personId !== undefined) useBrowse.getState().showPerson(personId);
      else useBrowse.getState().showAll();
    }
    return result;
  } catch (e) {
    if (e instanceof ApiError && e.status === 404) {
      toast(t('groupGone'));
      if (shownHere) useBrowse.getState().dropGroup(false);
      return null;
    }
    throw e;
  } finally {
    if (shownHere) endDecision();
  }
}

/** "Looks like Dana?" with Yes and No. Both are off while an answer is on its way. */
function GroupSuggestion({ suggestion, busy, onYes, onNo }: { suggestion: NonNullable<FaceCluster['suggestion']>; busy: boolean; onYes: () => void; onNo: () => void }) {
  const name = iso(suggestion.person_name);
  return (
    <div className="group-suggest" role="group" aria-label={t('groupSuggestLooks', { name })} data-testid="group-suggestion">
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
      <FaceGrid faces={faces.items} loading={faces.loading} hasMore={faces.hasMore} loadMore={faces.loadMore} scope={groupScope}>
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

/** Groups of unnamed faces, 50 at a time (often 900 or more). A new grouping starts over. */
function useGroups(epoch: number) {
  const [items, setItems] = useState<FaceCluster[] | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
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
  const loadAll = useCallback(async (): Promise<boolean> => {
    if (state.current.cursor === null) return false;
    controller.current?.abort();
    bulk.current?.abort();
    const c = new AbortController();
    bulk.current = c;
    setLoading(true);
    let from: string | null = state.current.cursor;
    let acc: FaceCluster[] = state.current.items ?? [];
    let restarted = false;
    setProgress(acc.length);
    try {
      for (;;) {
        let page;
        try {
          page = await call(api.GET('/face-clusters', { params: { query: { limit: GROUP_BULK, ...(from ? { cursor: from } : {}) } }, signal: c.signal }));
        } catch (e) {
          if (isAbort(e)) return false;
          if (from && !restarted && e instanceof ApiError && e.status === 404) {
            restarted = true;
            from = null;
            acc = [];
            continue;
          }
          toastError(t('groupsLoadFailed'));
          return false;
        }
        const seen = new Set(acc.map((g) => g.id));
        acc = [...acc, ...page.items.filter((g) => !seen.has(g.id))];
        from = page.next_cursor;
        setItems(acc);
        setCursor(from);
        setProgress(acc.length);
        if (from === null) return true;
      }
    } finally {
      if (bulk.current === c) {
        bulk.current = null;
        setProgress(null);
        setLoading(false);
      }
    }
  }, []);

  const refreshing = useRef<AbortController | null>(null);
  /**
   * Bring the loaded groups up to date (new suggestions, a group that was named) without starting over:
   * the same number of groups is read again from the first page, and the list is replaced in place,
   * so the scroll position, the open group and any half-made choice stay.
   */
  const refresh = useCallback(async () => {
    const want = state.current.items?.length ?? 0;
    if (want === 0 || bulk.current) return;
    refreshing.current?.abort();
    const c = new AbortController();
    refreshing.current = c;
    try {
      let from: string | null = null;
      let acc: FaceCluster[] = [];
      for (;;) {
        const page: { items: FaceCluster[]; next_cursor: string | null } = await call(api.GET('/face-clusters', { params: { query: { limit: GROUP_BULK, ...(from ? { cursor: from } : {}) } }, signal: c.signal }));
        const seen = new Set(acc.map((g) => g.id));
        acc = [...acc, ...page.items.filter((g) => !seen.has(g.id))];
        from = page.next_cursor;
        if (from === null || acc.length >= want) break;
      }
      // Pages loaded meanwhile (or an answer to another request) win over this one.
      if (c.signal.aborted || bulk.current || (state.current.items?.length ?? 0) !== want) return;
      setItems(acc);
      setCursor(from);
    } catch {
      // Cancelled, or the groups were replaced (the other event reloads them).
    }
  }, []);

  return {
    items,
    loading,
    hasMore: cursor !== null,
    refresh,
    progress,
    loadMore: () => cursor && fetchPage(cursor),
    loadAll,
    stop: () => bulk.current?.abort(),
    reload: () => setN((x) => x + 1),
  };
}

const GROUP_ROW = 64;

/** Focus a group's card once it is in the page (a virtual list draws it after the scroll). */
function focusGroup(root: HTMLElement | null, id: number, tries = 12): void {
  const card = root?.querySelector<HTMLButtonElement>(`[data-cluster-id="${id}"]`);
  if (card) {
    card.focus();
    return;
  }
  if (tries > 0) requestAnimationFrame(() => focusGroup(root, id, tries - 1));
}

function GroupsView({ onNamed }: { onNamed: () => void }) {
  const epoch = useLive((s) => s.clustersEpoch);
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
  const root = useRef<HTMLDivElement>(null);
  // A group that left the list (named, left out) or an opened group that was closed: keep the keyboard focus in the list.
  const [pending, setPending] = useState<{ id: number; index: number } | null>(null);
  const hint = useNoHint();
  const items = useMemo(() => groups.items ?? [], [groups.items]);

  // Suggestions arrive in the background: read the loaded groups again, in place.
  const first = useRef(true);
  const { refresh } = groups;
  useEffect(() => {
    if (first.current) first.current = false;
    else void refresh();
  }, [suggestionsEpoch, refresh]);

  // Only the groups in view are drawn: with over a thousand groups the list must stay light.
  const scroller = useCallback(() => (list.current?.closest('.panel') as HTMLElement | null) ?? list.current?.parentElement ?? null, []);
  const virtual = useVirtualizer({
    count: items.length,
    getScrollElement: scroller,
    estimateSize: () => GROUP_ROW,
    overscan: 8,
    scrollMargin: margin,
    getItemKey: (i) => items[i]?.id ?? i,
    measureElement: (el) => Math.round(el.getBoundingClientRect().height) || GROUP_ROW,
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
  // Runs after every render on purpose: what sits above the list can change; it sets state only when the offset moved.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useLayoutEffect(() => {
    const el = list.current;
    const box = scroller();
    if (!el || !box) return;
    const m = Math.round(el.getBoundingClientRect().top - box.getBoundingClientRect().top + box.scrollTop);
    if (m !== margin) setMargin(m);
  });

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
    const gone = !items.some((g) => g.id === pending.id);
    // The group is still there: back to it. Gone: the next one, or the previous one when it was the last.
    const at = gone ? Math.min(pending.index, items.length - 1) : items.findIndex((g) => g.id === pending.id);
    if (at >= 0) goTo(at, 'auto');
    else list.current?.focus();
  }, [pending, open, groups.loading, items, goTo]);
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
    if (firstEpoch.current) firstEpoch.current = false;
    else setOpen(null);
  }, [epoch]);

  const openGroup = (g: FaceCluster) => {
    setPending(null);
    setLastGroup(g.id);
    setOpen({ id: g.id, count: g.face_count, photos: g.photo_count });
  };

  async function answer(g: FaceCluster, action: 'confirm' | 'reject') {
    const sug = g.suggestion;
    if (!sug || busy.has(g.id)) return;
    setBusy((b) => new Set(b).add(g.id));
    try {
      const result = await sendGroupDecision(g.id, action, sug.person_id);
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
      setBusy((b) => {
        const next = new Set(b);
        next.delete(g.id);
        return next;
      });
    }
  }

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
          groups.reload();
          onNamed();
        }}
        onRefresh={() => void groups.refresh()}
      />
    );
  }
  const menu = (g: FaceCluster): MenuItem[] => [
    { id: 'group-show', label: t('peopleShowPhotosN', { count: g.photo_count }), disabled: g.photo_count === 0, onSelect: () => showGroup(g.id, g.face_count) },
    { id: 'group-open', label: t('peopleOpenItem'), onSelect: () => openGroup(g) },
  ];
  const anySuggestion = items.some((g) => g.suggestion);
  return (
    <div data-testid="groups-view" ref={root}>
      {groups.items?.length === 0 && <p className="hint">{t('groupsNone')}</p>}
      {anySuggestion && hint.show && (
        <p className="hint" data-testid="group-no-hint">
          {t('groupSuggestNoHint')}
        </p>
      )}
      <ul className="plain group-list virtual" ref={list} aria-label={t('groupsList')} tabIndex={-1} style={{ blockSize: virtual.getTotalSize() }}>
        {virtual.getVirtualItems().map((row) => {
          const g = items[row.index];
          if (!g) return null;
          return (
            <li
              key={g.id}
              data-index={row.index}
              ref={virtual.measureElement}
              aria-setsize={items.length}
              aria-posinset={row.index + 1}
              style={{ transform: `translateY(${row.start - virtual.options.scrollMargin}px)` }}
            >
              <button
                type="button"
                className={`group-card${g.id === marked ? ' current' : ''}`}
                data-testid="group-card"
                data-cluster-id={g.id}
                data-shown={g.id === shownGroup ? 'true' : undefined}
                aria-current={g.id === marked ? 'true' : undefined}
                aria-label={t('groupOpen', { count: g.face_count })}
                onClick={() => openGroup(g)}
                onContextMenu={(e) => showMenu(e, menu(g))}
                onKeyDown={(e) => {
                  menuKey(e, menu(g));
                  if (e.defaultPrevented) return;
                  if (e.key === 'ArrowDown' && row.index < items.length - 1) {
                    e.preventDefault();
                    goTo(row.index + 1, 'auto');
                  } else if (e.key === 'ArrowUp' && row.index > 0) {
                    e.preventDefault();
                    goTo(row.index - 1, 'auto');
                  } else if (e.key === 'Home' || e.key === 'End') {
                    // The first or last loaded group: scroll there, then focus its card.
                    e.preventDefault();
                    if (e.key === 'Home') goTo(0, 'start');
                    else goTo(items.length - 1, 'end');
                  }
                }}
              >
                <span className="group-samples" aria-hidden="true">
                  {g.sample_face_ids.slice(0, 4).map((fid) => (
                    <LazyFaceThumb key={fid} faceId={fid} revision={0} label="" />
                  ))}
                </span>
                <span className="count">{g.face_count}</span>
              </button>
              {g.suggestion && <GroupSuggestion suggestion={g.suggestion} busy={busy.has(g.id)} onYes={() => void answer(g, 'confirm')} onNo={() => void answer(g, 'reject')} />}
            </li>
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
          <button type="button" data-testid="groups-more" disabled={groups.loading} onClick={groups.loadMore}>
            {t('groupsLoadMore')}
          </button>
          <button type="button" data-testid="groups-last" disabled={groups.loading} onClick={() => void loadLast()}>
            {t('groupsLoadLast')}
          </button>
        </div>
      )}
      {atLast && items.length > 1 && (
        <button type="button" data-testid="groups-first" onClick={() => setJump('first')}>
          ↑ {t('groupsToFirst')}
        </button>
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
      <div className="row wrap">
        <button type="button" className="primary" data-testid="person-show" disabled={person.photo_count === 0} onClick={() => showPerson(person.id)}>
          {t('peopleShowPhotosN', { count: person.photo_count })}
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
          <FaceGrid faces={suggested.items} loading={suggested.loading} hasMore={suggested.hasMore} loadMore={suggested.loadMore} scope={ALL_SCOPE}>
            {(f, i) => <SuggestionCell face={f} index={i} onDone={() => { suggested.reload(); confirmed.reload(); onChanged(); }} />}
          </FaceGrid>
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

function PeopleList({ onOpen, reloadKey, lastId }: { onOpen: (p: Person) => void; reloadKey: number; lastId: number | null }) {
  const epoch = useLive((s) => s.peopleEpoch);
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
  // Coming back from a person: the row is easy to find again.
  const lastRow = useRef<HTMLButtonElement | null>(null);
  useEffect(() => {
    if (people.data) lastRow.current?.scrollIntoView?.({ block: 'nearest' });
  }, [people.data]);
  return (
    <div data-testid="people-list">
      <button type="button" data-testid="person-new" onClick={() => setAdding(true)}>
        + {t('peopleNew')}
      </button>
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
        {people.data?.map((p) => (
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
              <span dir="auto" className="name">
                {p.name}
              </span>
              <span className="count" title={t('peopleCount', { count: p.confirmed_count })}>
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
  const [bump, setBump] = useState(0);
  // The person last opened stays marked in the list after going back.
  const [lastId, setLastId] = useState<number | null>(null);
  useEffect(() => {
    if (openId !== null) setLastId(openId);
  }, [openId]);
  // No face is chosen once the list it was in is gone.
  useEffect(() => {
    useFaceFocus.getState().choose(null);
  }, [view, openId]);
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
            }}
            onKeyDown={(e) => onKey(e, i)}
          >
            {t(VIEW_LABEL[v])}
          </button>
        ))}
      </div>
      {view === 'people' &&
        (openId !== null && current ? (
          <PersonDetail person={current} onBack={() => setOpenId(null)} onChanged={() => setBump((n) => n + 1)} />
        ) : (
          <PeopleList onOpen={(p) => setOpenId(p.id)} reloadKey={bump} lastId={lastId} />
        ))}
      {view === 'groups' && <GroupsView onNamed={() => setBump((n) => n + 1)} />}
      {view === 'suggestions' && <SuggestionsView />}
    </div>
  );
}
