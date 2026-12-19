import { useEffect, useRef, useState } from 'react';

import { isAbort } from '../api/errors';
import { useAutoRetry } from './autoRetry';
import { readSearch, type SearchInfo } from './queries';
import { useLive } from '../state/events';
import type { SearchKind } from '../state/searchPlan';

export interface SearchRead {
  kind: SearchKind;
  /** What the server read; set once `kind` is `names`, and for `results` when the read worked. */
  info: SearchInfo | null;
  /** For `names`: one list of person IDs per name, for the filter `person_any`. */
  personAny: number[][];
}

const NONE: SearchRead = { kind: 'none', info: null, personAny: [] };

/**
 * A search of names only is a normal list (like a folder), not ranked results. This reads the names
 * first and decides. A name that fits more people than the server lists (`person_count` above the list)
 * cannot go into a filter, so that search keeps the ranked results.
 */
export function classifyRead(info: SearchInfo): SearchRead {
  const names = info.reads && info.people.length > 0 && info.otherWords.trim() === '' && info.people.every((p) => p.persons.length >= p.personCount);
  if (!names) return { kind: 'results', info, personAny: [] };
  return { kind: 'names', info, personAny: info.people.map((p) => p.persons.map((x) => x.id)) };
}

/** The first quiet re-read waits this long after a people change; later ones at most one per `QUIET_EVERY_MS`. */
export const QUIET_LEAD_MS = 3000;
export const QUIET_EVERY_MS = 15000;

/** What decides whether a read changed for the list: the kind, and the people with their IDs and names. */
function signature(r: SearchRead): string {
  if (!r.info) return `${r.kind}|none`;
  return `${r.kind}|${JSON.stringify(r.info.people.map((p) => [p.text, p.personCount, p.persons.map((x) => [x.id, x.name])]))}`;
}

/**
 * Reads the names of the committed search. While the first answer for a search text is on its way the
 * kind is `reading`. Once read, the same read is returned for the same text: people changes (which come
 * often while the AI worker runs) only start a quiet, throttled re-read in the background that replaces
 * the read when the kind or the people really differ, so the list on screen is not reloaded.
 */
export function useSearchRead(search: string, enabled: boolean): SearchRead {
  const peopleEpoch = useLive((s) => s.peopleEpoch);
  const epoch = useLive((s) => s.epoch);
  const [failure, setFailure] = useState<unknown>(null);
  const [again, setAgain] = useState(0);
  useAutoRetry(failure, false, () => setAgain((n) => n + 1));
  const [state, setState] = useState<{ search: string; read: SearchRead } | null>(null);

  const active = enabled && !!search;
  const stateRef = useRef(state);
  stateRef.current = state;
  // The quiet re-read: one at a time, never aborted by a newer event, only by another search text.
  const quiet = useRef({ timer: undefined as ReturnType<typeof setTimeout> | undefined, dirty: false, inflight: false, last: 0, controller: null as AbortController | null });
  const seen = useRef({ people: peopleEpoch, epoch });
  const schedule = useRef<() => void>(() => undefined);

  useEffect(() => {
    if (!active) {
      setState(null);
      return;
    }
    const controller = new AbortController();
    const started = { people: seen.current.people, epoch: seen.current.epoch };
    readSearch(search, controller.signal)
      .then((info) => {
        setFailure(null);
        setState({ search, read: classifyRead(info) });
        // Something changed while this was on its way: check again quietly.
        if (started.people !== seen.current.people || started.epoch !== seen.current.epoch) {
          quiet.current.dirty = true;
          schedule.current();
        }
      })
      // The ranked search shows the error itself.
      .catch((e) => {
        if (!isAbort(e)) {
          setFailure(e);
          setState({ search, read: { kind: 'results', info: null, personAny: [] } });
        }
      });
    return () => controller.abort();
  }, [search, active, again]);

  useEffect(() => {
    if (!active) return;
    const q = quiet.current;
    const run = () => {
      q.timer = undefined;
      q.dirty = false;
      q.inflight = true;
      q.last = Date.now();
      const controller = new AbortController();
      q.controller = controller;
      readSearch(search, controller.signal, true)
        .then((info) => {
          const current = stateRef.current;
          if (controller.signal.aborted || !current || current.search !== search) return;
          const next = classifyRead(info);
          if (signature(next) === signature(current.read)) return;
          // Keep the identity of the IDs when they are the same, so memos and the list key stay.
          if (JSON.stringify(next.personAny) === JSON.stringify(current.read.personAny)) next.personAny = current.read.personAny;
          setFailure(null);
          setState({ search, read: next });
        })
        .catch(() => undefined) // A failed quiet re-read keeps the current read and shows nothing.
        .finally(() => {
          if (q.controller !== controller) return;
          q.inflight = false;
          q.controller = null;
          schedule.current();
        });
    };
    schedule.current = () => {
      if (q.timer !== undefined || q.inflight || !q.dirty) return;
      q.timer = setTimeout(run, Math.max(QUIET_LEAD_MS, q.last + QUIET_EVERY_MS - Date.now()));
    };
    return () => {
      clearTimeout(q.timer);
      q.timer = undefined;
      q.dirty = false;
      q.inflight = false;
      q.controller?.abort();
      q.controller = null;
      schedule.current = () => undefined;
    };
  }, [search, active]);

  useEffect(() => {
    if (seen.current.people === peopleEpoch && seen.current.epoch === epoch) return;
    seen.current = { people: peopleEpoch, epoch };
    quiet.current.dirty = true;
    schedule.current();
  }, [peopleEpoch, epoch]);

  if (!active) return NONE;
  if (state && state.search === search) return state.read;
  return { kind: 'reading', info: null, personAny: [] };
}
