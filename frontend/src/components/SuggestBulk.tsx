import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';

import type { Face } from '../api/types';
import { decideSuggested } from '../data/people';
import { t } from '../i18n/strings';
import { facesText } from '../lib/groupBulk';
import { iso } from '../lib/peopleText';
import { faceBulkText, pickFaceRange, pickOfFace, runFaceBulk, strongFaces, summarizeFaces, type FacePick } from '../lib/suggestBulk';
import { useNav } from '../state/nav';
import { toast } from '../state/toast';
import { Dialog } from './Dialog';

type Action = 'confirm' | 'reject';

export interface SuggestBulkState {
  selecting: boolean;
  setSelecting: (on: boolean) => void;
  selected: ReadonlyMap<number, FacePick>;
  toggle: (face: Face, range: boolean) => void;
  selectAll: () => Promise<void>;
  clear: () => void;
  acceptStrong: () => Promise<void>;
  ask: (action: Action) => void;
  confirm: Action | null;
  cancelConfirm: () => void;
  start: () => Promise<void>;
  /** Faces loaded while "Select all" reads on; null when idle. */
  loadingAll: number | null;
  progress: { sent: number; total: number } | null;
  stop: () => void;
  message: string | null;
}

/**
 * Select several suggested faces and answer them together. The picks are a snapshot of what was seen
 * (person and revision); nothing is sent before the summary is confirmed.
 */
export function useSuggestBulk(opts: {
  faces: readonly Face[];
  /** Every suggested face of the list, reading the pages that are not loaded yet. */
  loadAll: (onCount: (n: number) => void) => Promise<Face[]>;
  /** The list changed: read it again, keeping its place. */
  afterRun: () => void | Promise<void>;
}): SuggestBulkState {
  const { faces, loadAll, afterRun } = opts;
  const [selecting, setSelectingRaw] = useState(false);
  const [selected, setSelected] = useState<ReadonlyMap<number, FacePick>>(new Map());
  const [confirm, setConfirm] = useState<Action | null>(null);
  const [loadingAll, setLoadingAll] = useState<number | null>(null);
  const [progress, setProgress] = useState<{ sent: number; total: number } | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const anchor = useRef<number | null>(null);
  const stopRequested = useRef(false);
  const alive = useRef(true);
  const running = useRef(false);
  const facesRef = useRef(faces);
  facesRef.current = faces;
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
      stopRequested.current = true;
    };
  }, []);

  const setSelecting = useCallback((on: boolean) => {
    setSelectingRaw(on);
    if (!on) {
      setSelected(new Map());
      setConfirm(null);
      anchor.current = null;
    }
    setMessage(null);
  }, []);

  const toggle = useCallback((face: Face, range: boolean) => {
    const pick = pickOfFace(face);
    if (!pick) return;
    const from = anchor.current;
    setSelected((old) => {
      const next = new Map(old);
      if (range && from !== null && from !== face.id) {
        // The range takes the state the clicked face gets.
        const adding = !old.has(face.id);
        for (const p of pickFaceRange(facesRef.current, from, face.id)) {
          if (adding) next.set(p.faceId, p);
          else next.delete(p.faceId);
        }
      } else if (old.has(face.id)) next.delete(face.id);
      else next.set(face.id, pick);
      return next;
    });
    anchor.current = face.id;
    setMessage(null);
  }, []);

  const readAll = useCallback(async () => {
    setLoadingAll(0);
    try {
      return await loadAll((n) => alive.current && setLoadingAll(n));
    } finally {
      if (alive.current) setLoadingAll(null);
    }
  }, [loadAll]);

  const selectAll = useCallback(async () => {
    const all = await readAll();
    if (!alive.current) return;
    setSelected(new Map(all.flatMap((f) => pickOfFace(f) ?? []).map((p) => [p.faceId, p])));
    setMessage(null);
  }, [readAll]);

  const acceptStrong = useCallback(async () => {
    const all = await readAll();
    if (!alive.current) return;
    const strong = strongFaces(all);
    if (strong.length === 0) {
      toast(t('sugNoStrong'));
      return;
    }
    setSelected(new Map(strong.map((p) => [p.faceId, p])));
    setMessage(null);
    setConfirm('confirm');
  }, [readAll]);

  const ask = useCallback((action: Action) => setConfirm(action), []);
  const cancelConfirm = useCallback(() => setConfirm(null), []);

  const start = useCallback(async () => {
    const action = confirm;
    if (!action || running.current) return;
    const picks = [...selected.values()];
    if (picks.length === 0) return;
    running.current = true;
    stopRequested.current = false;
    setConfirm(null);
    setMessage(null);
    const result = await runFaceBulk(picks, {
      send: (chunk) => decideSuggested(chunk, action),
      stopRequested: () => stopRequested.current,
      onProgress: (sent, total) => alive.current && setProgress({ sent, total }),
    });
    running.current = false;
    if (!alive.current) return;
    setProgress(null);
    const done = new Set(result.settled);
    setSelected((old) => new Map([...old].filter(([id]) => !done.has(id))));
    setMessage(faceBulkText(action, result));
    await afterRun();
  }, [confirm, selected, afterRun]);

  // Esc leaves selecting (a dialog or a running save handles its own keys).
  useEffect(() => {
    if (!selecting) return;
    const onKey = (e: KeyboardEvent) => {
      // The viewer closes on Esc and nothing else then.
      if (e.key === 'Escape' && !confirm && !running.current && !e.defaultPrevented && useNav.getState().viewerId === null) setSelecting(false);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [selecting, confirm, setSelecting]);

  return {
    selecting,
    setSelecting,
    selected,
    toggle,
    selectAll,
    clear: () => setSelected(new Map()),
    acceptStrong,
    ask,
    confirm,
    cancelConfirm,
    start,
    loadingAll,
    progress,
    stop: () => {
      stopRequested.current = true;
    },
    message,
  };
}

export const SuggestBulkCtx = createContext<SuggestBulkState | null>(null);

/** The tick of one suggested face, shown while selecting. The face picture next to it still shows the photo. */
export function SuggestTick({ face }: { face: Face }) {
  const bulk = useContext(SuggestBulkCtx);
  if (!bulk?.selecting || !pickOfFace(face)) return null;
  const name = iso(face.person_name ?? '');
  return (
    <input
      type="checkbox"
      className="face-tick"
      data-testid="face-tick"
      data-face-id={face.id}
      checked={bulk.selected.has(face.id)}
      aria-label={t('sugPickLabel', { name })}
      onChange={() => undefined}
      onClick={(e) => bulk.toggle(face, e.shiftKey)}
    />
  );
}

/** The controls above a list of suggested faces, and the summary before anything is saved. */
export function SuggestBar({ bulk, children }: { bulk: SuggestBulkState; children?: ReactNode }) {
  const summary = useMemo(() => summarizeFaces(bulk.selected), [bulk.selected]);
  const busy = bulk.progress !== null || bulk.loadingAll !== null;
  return (
    <>
      <div className="row wrap">
        <button type="button" data-testid="sug-select" aria-pressed={bulk.selecting} disabled={bulk.progress !== null} onClick={() => bulk.setSelecting(!bulk.selecting)}>
          {bulk.selecting ? t('sugSelectDone') : t('sugSelectMode')}
        </button>
        {children}
      </div>
      {bulk.selecting && (
        <div className="choose-bar" role="group" aria-label={t('sugSelectBar')} data-testid="sug-bar">
          <p className="hint">{t('sugSelectHint')}</p>
          <div className="row wrap">
            <strong aria-live="polite" data-testid="sug-count">
              {t('sugSelectedCount', { count: bulk.selected.size })}
            </strong>
            <button type="button" data-testid="sug-all" disabled={busy} onClick={() => void bulk.selectAll()}>
              {t('sugSelectAll')}
            </button>
            <button type="button" data-testid="sug-clear" disabled={busy || bulk.selected.size === 0} onClick={bulk.clear}>
              {t('sugSelectClear')}
            </button>
            <button type="button" className="primary" data-testid="sug-accept" disabled={busy || bulk.selected.size === 0} onClick={() => bulk.ask('confirm')}>
              {t('sugAcceptSelected')}
            </button>
            <button type="button" data-testid="sug-reject" disabled={busy || bulk.selected.size === 0} onClick={() => bulk.ask('reject')}>
              {t('sugRejectSelected')}
            </button>
            <button type="button" data-testid="sug-strong" title={t('sugAcceptStrongHint')} disabled={busy} onClick={() => void bulk.acceptStrong()}>
              {t('sugAcceptStrong')}
            </button>
          </div>
        </div>
      )}
      {bulk.loadingAll !== null && (
        <p role="status" aria-live="polite" data-testid="sug-loading">
          {t('sugLoadingAll', { count: bulk.loadingAll })}
        </p>
      )}
      {bulk.progress !== null && (
        <div className="row wrap" data-testid="sug-progress">
          <span role="status" aria-live="polite">
            {t('sugProgress', { sent: bulk.progress.sent, total: bulk.progress.total })}
          </span>
          <button type="button" data-testid="sug-stop" onClick={bulk.stop}>
            {t('groupsStop')}
          </button>
        </div>
      )}
      {bulk.message && (
        <p role="status" aria-live="polite" data-testid="sug-message">
          {bulk.message}
        </p>
      )}
      {bulk.confirm && bulk.selected.size > 0 && (
        <Dialog title={bulk.confirm === 'confirm' ? t('sugAcceptTitle') : t('sugRejectTitle')} onClose={bulk.cancelConfirm}>
          <ul className="plain" data-testid="sug-confirm-lines">
            {summary.people.map((p) => (
              <li key={p.personId} dir="ltr">
                {t('sugConfirmLine', { name: iso(p.name), faces: facesText(p.faces) })}
              </li>
            ))}
          </ul>
          <p>
            <strong data-testid="sug-confirm-total">{t('sugConfirmTotal', { faces: facesText(summary.faces) })}</strong>
          </p>
          <p className="hint" data-testid="sug-confirm-note">
            {bulk.confirm === 'confirm' ? t('sugAcceptNote') : t('sugRejectNote')}
          </p>
          <div className="row end">
            <button type="button" data-autofocus data-testid="sug-confirm-cancel" onClick={bulk.cancelConfirm}>
              {t('cancel')}
            </button>
            <button type="button" className="primary" data-testid="sug-confirm-go" onClick={() => void bulk.start()}>
              {t('sugConfirmDo')}
            </button>
          </div>
        </Dialog>
      )}
    </>
  );
}
