import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';

import type { Face, Person } from '../api/types';
import { decideFacePicks } from '../data/people';
import { t } from '../i18n/strings';
import { facesText } from '../lib/groupBulk';
import { iso } from '../lib/peopleText';
import { runFaceBulk } from '../lib/suggestBulk';
import { pickOfUnknown, pickUnknownRange, unknownBulkText, type UnknownAction, type UnknownPick } from '../lib/unknownBulk';
import { useNav } from '../state/nav';
import { Dialog } from './Dialog';
import { PersonPicker } from './FaceParts';

export interface UnknownBulkState {
  selecting: boolean;
  setSelecting: (on: boolean) => void;
  selected: ReadonlyMap<number, UnknownPick>;
  toggle: (face: Face, range: boolean) => void;
  selectAll: () => Promise<void>;
  clear: () => void;
  /** Ask for the summary of "Bring back". */
  askBack: () => void;
  /** Open the person picker; the chosen person goes into the summary of "Name". */
  askName: () => void;
  naming: boolean;
  closePicker: () => void;
  pickPerson: (p: Person) => void;
  confirm: { action: UnknownAction; person: Person | null } | null;
  cancelConfirm: () => void;
  start: () => Promise<void>;
  loadingAll: number | null;
  progress: { sent: number; total: number } | null;
  stop: () => void;
  message: string | null;
}

/**
 * Select several unknown faces and bring them back or name them. The picks are a snapshot (id and
 * revision); nothing is sent before the summary is confirmed.
 */
export function useUnknownBulk(opts: {
  faces: readonly Face[];
  loadAll: (onCount: (n: number) => void) => Promise<Face[]>;
  /** Called with the faces the server answered for, to take them out of the list at once. */
  afterRun: (settled: number[]) => void | Promise<void>;
}): UnknownBulkState {
  const { faces, loadAll, afterRun } = opts;
  const [selecting, setSelectingRaw] = useState(false);
  const [selected, setSelected] = useState<ReadonlyMap<number, UnknownPick>>(new Map());
  const [naming, setNaming] = useState(false);
  const [confirm, setConfirm] = useState<{ action: UnknownAction; person: Person | null } | null>(null);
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
      setNaming(false);
      anchor.current = null;
    }
    setMessage(null);
  }, []);

  const toggle = useCallback((face: Face, range: boolean) => {
    const pick = pickOfUnknown(face);
    if (!pick) return;
    const from = anchor.current;
    setSelected((old) => {
      const next = new Map(old);
      if (range && from !== null && from !== face.id) {
        const adding = !old.has(face.id);
        for (const p of pickUnknownRange(facesRef.current, from, face.id)) {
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

  const selectAll = useCallback(async () => {
    setLoadingAll(0);
    let all: Face[];
    try {
      all = await loadAll((n) => alive.current && setLoadingAll(n));
    } finally {
      if (alive.current) setLoadingAll(null);
    }
    if (!alive.current) return;
    setSelected(new Map(all.flatMap((f) => pickOfUnknown(f) ?? []).map((p) => [p.faceId, p])));
    setMessage(null);
  }, [loadAll]);

  const start = useCallback(async () => {
    const c = confirm;
    if (!c || running.current) return;
    const picks = [...selected.values()];
    if (picks.length === 0) return;
    running.current = true;
    stopRequested.current = false;
    setConfirm(null);
    setMessage(null);
    const result = await runFaceBulk(picks, {
      send: (chunk) => decideFacePicks(chunk, c.action, c.person?.id),
      stopRequested: () => stopRequested.current,
      onProgress: (sent, total) => alive.current && setProgress({ sent, total }),
    });
    running.current = false;
    if (!alive.current) return;
    setProgress(null);
    const done = new Set(result.settled);
    setSelected((old) => new Map([...old].filter(([id]) => !done.has(id))));
    setMessage(unknownBulkText(c.action, c.person?.name ?? null, result));
    await afterRun(result.settled);
  }, [confirm, selected, afterRun]);

  // Esc leaves selecting (a dialog or a running save handles its own keys).
  useEffect(() => {
    if (!selecting) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !confirm && !naming && !running.current && !e.defaultPrevented && useNav.getState().viewerId === null) setSelecting(false);
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [selecting, confirm, naming, setSelecting]);

  return {
    selecting,
    setSelecting,
    selected,
    toggle,
    selectAll,
    clear: () => setSelected(new Map()),
    askBack: () => setConfirm({ action: 'clear', person: null }),
    askName: () => setNaming(true),
    naming,
    closePicker: () => setNaming(false),
    pickPerson: (p) => setConfirm({ action: 'confirm', person: p }),
    confirm,
    cancelConfirm: () => setConfirm(null),
    start,
    loadingAll,
    progress,
    stop: () => {
      stopRequested.current = true;
    },
    message,
  };
}

export const UnknownBulkCtx = createContext<UnknownBulkState | null>(null);

/** The tick of one unknown face, shown while selecting. */
export function UnknownTick({ face, index }: { face: Face; index: number }) {
  const bulk = useContext(UnknownBulkCtx);
  if (!bulk?.selecting || !pickOfUnknown(face)) return null;
  return (
    <input
      type="checkbox"
      className="face-tick"
      data-testid="face-tick"
      data-face-id={face.id}
      checked={bulk.selected.has(face.id)}
      aria-label={t('unknownPickLabel', { n: index + 1 })}
      onChange={() => undefined}
      onClick={(e) => bulk.toggle(face, e.shiftKey)}
    />
  );
}

/** The controls above the list of unknown faces, and the summary before anything is saved. */
export function UnknownBar({ bulk }: { bulk: UnknownBulkState }) {
  const busy = bulk.progress !== null || bulk.loadingAll !== null;
  const n = bulk.selected.size;
  const c = bulk.confirm;
  return (
    <>
      <div className="row wrap">
        <button type="button" data-testid="unk-select" aria-pressed={bulk.selecting} disabled={bulk.progress !== null} onClick={() => bulk.setSelecting(!bulk.selecting)}>
          {bulk.selecting ? t('sugSelectDone') : t('sugSelectMode')}
        </button>
      </div>
      {bulk.selecting && (
        <div className="choose-bar" role="group" aria-label={t('unknownSelectBar')} data-testid="unk-bar">
          <p className="hint">{t('unknownSelectHint')}</p>
          <div className="row wrap">
            <strong aria-live="polite" data-testid="unk-count">
              {t('sugSelectedCount', { count: n })}
            </strong>
            <button type="button" data-testid="unk-all" disabled={busy} onClick={() => void bulk.selectAll()}>
              {t('sugSelectAll')}
            </button>
            <button type="button" data-testid="unk-clear" disabled={busy || n === 0} onClick={bulk.clear}>
              {t('sugSelectClear')}
            </button>
            <button type="button" className="primary" data-testid="unk-back" disabled={busy || n === 0} onClick={bulk.askBack}>
              {t('unknownBringBack')}
            </button>
            <button type="button" data-testid="unk-name" disabled={busy || n === 0} onClick={bulk.askName}>
              {t('unknownName')}
            </button>
          </div>
        </div>
      )}
      {bulk.loadingAll !== null && (
        <p role="status" aria-live="polite" data-testid="unk-loading">
          {t('unknownLoadingAll', { count: bulk.loadingAll })}
        </p>
      )}
      {bulk.progress !== null && (
        <div className="row wrap" data-testid="unk-progress">
          <span role="status" aria-live="polite">
            {t('sugProgress', { sent: bulk.progress.sent, total: bulk.progress.total })}
          </span>
          <button type="button" data-testid="unk-stop" onClick={bulk.stop}>
            {t('groupsStop')}
          </button>
        </div>
      )}
      {bulk.message && (
        <p role="status" aria-live="polite" data-testid="unk-message">
          {bulk.message}
        </p>
      )}
      {bulk.naming && n > 0 && <PersonPicker title={t('unknownName')} onPick={bulk.pickPerson} onClose={bulk.closePicker} />}
      {c && n > 0 && (
        <Dialog title={c.action === 'clear' ? t('unknownBackTitle') : t('unknownNameTitle', { name: iso(c.person?.name ?? '') })} onClose={bulk.cancelConfirm}>
          <p>
            <strong data-testid="unk-confirm-total">{t('sugConfirmTotal', { faces: facesText(n) })}</strong>
          </p>
          <p className="hint" data-testid="unk-confirm-note">
            {c.action === 'clear' ? t('unknownBackNote') : t('unknownNameNote', { name: iso(c.person?.name ?? '') })}
          </p>
          <div className="row end">
            <button type="button" data-autofocus data-testid="unk-confirm-cancel" onClick={bulk.cancelConfirm}>
              {t('cancel')}
            </button>
            <button type="button" className="primary" data-testid="unk-confirm-go" onClick={() => void bulk.start()}>
              {c.action === 'clear' ? t('unknownBackDo') : t('unknownNameDo')}
            </button>
          </div>
        </Dialog>
      )}
    </>
  );
}
