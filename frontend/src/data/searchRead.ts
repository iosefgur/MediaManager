import { useEffect, useState } from 'react';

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

/** Reads the names of the committed search. While the answer is on its way the kind is `reading`. */
export function useSearchRead(search: string, enabled: boolean): SearchRead {
  const peopleEpoch = useLive((s) => s.peopleEpoch);
  const [failure, setFailure] = useState<unknown>(null);
  const [again, setAgain] = useState(0);
  useAutoRetry(failure, false, () => setAgain((n) => n + 1));
  const [state, setState] = useState<{ search: string; epoch: number; read: SearchRead } | null>(null);

  useEffect(() => {
    if (!enabled || !search) return;
    const controller = new AbortController();
    readSearch(search, controller.signal)
      .then((info) => {
        setFailure(null);
        setState({ search, epoch: peopleEpoch, read: classifyRead(info) });
      })
      // The ranked search shows the error itself.
      .catch((e) => {
        if (!isAbort(e)) {
          setFailure(e);
          setState({ search, epoch: peopleEpoch, read: { kind: 'results', info: null, personAny: [] } });
        }
      });
    return () => controller.abort();
  }, [search, enabled, peopleEpoch, again]);

  if (!enabled || !search) return NONE;
  if (state && state.search === search && state.epoch === peopleEpoch) return state.read;
  return { kind: 'reading', info: null, personAny: [] };
}
