import type { SearchInfo } from '../data/queries';
import { usePersonNames } from '../data/personNames';
import { t, type StringKey } from '../i18n/strings';
import { allNames, joinNames, remainingQuery } from '../lib/peopleText';
import { useBrowse } from '../state/browse';

const MAX_PEOPLE = 20;

/** The meaning message, only about the other words when names were found; none when only names were given. */
export function semanticMessage(info: SearchInfo): string | null {
  const { status } = info;
  if (status === 'used' || status === 'not_needed') return null;
  if (info.people.length > 0) {
    // Names were read and are searched without the worker; the message speaks only of the rest.
    if (!info.otherWords.trim()) return null;
    return t(`semanticWords_${status}` as StringKey, { words: info.otherWords });
  }
  return t(`semantic_${status}` as StringKey);
}

/** Fix one name to one of the people it fits, and search again for the rest (see SearchPerson). */
function pick(info: SearchInfo, index: number, personId: number): void {
  const b = useBrowse.getState();
  const have = b.filter.person_ids ?? [];
  if (!have.includes(personId)) b.patchFilter({ person_ids: [...have, personId] });
  b.setSearch(remainingQuery(info.people, index, info.otherWords));
}

/** How the server read the search: the names, the other words, and why a list is empty. */
export function SearchReading({ info, search }: { info: SearchInfo | null; search: string }) {
  const filterIds = useBrowse((s) => s.filter.person_ids);
  const idName = usePersonNames(filterIds ?? []);
  if (!info || info.query !== search) return null;
  const ambiguous = info.people.map((p, i) => ({ p, i })).filter(({ p }) => p.personCount > 1);
  const words = info.otherWords.trim();
  const together = info.people.length >= 2 && info.count === 0 && (words === '' || info.status === 'used');
  const meaning = semanticMessage(info);
  // Names from the server's text: a name that fits several people is shown as the words read.
  // People fixed in the filter (for example by picking one for an unclear name) are part of the reading.
  const fixed = (filterIds ?? []).map(idName);
  const shown = [...fixed, ...info.people.map((p) => (p.personCount > 1 ? p.text : (p.persons[0]?.name ?? p.text)))];
  if (info.people.length === 0 && fixed.length === 0 && !meaning) return null;

  return (
    <div className="search-reading" data-testid="search-reading" role="status">
      {shown.length > 0 && (
        <p className="banner info" data-testid="search-read" aria-label={t('searchReadLabel')} title={allNames(shown)} dir="auto">
          {words
            ? t('searchReadPeopleWords', { names: joinNames(shown), words })
            : t('searchReadPeople', { names: joinNames(shown) })}
        </p>
      )}
      {ambiguous.map(({ p, i }) => (
        <div key={`${i}-${p.text}`} className="banner info ambiguous" data-testid="search-ambiguous" role="group" aria-label={t('searchAmbiguousHint')}>
          <strong dir="auto">{t('searchAmbiguous', { name: p.text, count: p.personCount })}</strong>
          <ul className="plain row wrap">
            {p.persons.map((person) => (
              <li key={person.id}>
                <button
                  type="button"
                  data-testid="search-pick"
                  data-person-id={person.id}
                  disabled={(filterIds?.length ?? 0) >= MAX_PEOPLE && !filterIds?.includes(person.id)}
                  aria-label={t('searchPickLabel', { text: p.text, name: person.name })}
                  onClick={() => pick(info, i, person.id)}
                >
                  <span dir="auto">{t('searchPickPerson', { name: person.name })}</span>
                </button>
              </li>
            ))}
          </ul>
          {p.personCount > p.persons.length && <span className="hint">…</span>}
        </div>
      ))}
      {together && (
        <p className="banner" data-testid="search-never-together" dir="auto">
          {t('searchNeverTogether', { names: joinNames(shown) })} <span className="hint">{t('searchNeverTogetherHint')}</span>
        </p>
      )}
      {meaning && (
        <p className="banner" data-testid="search-semantic">
          {meaning}
        </p>
      )}
    </div>
  );
}
