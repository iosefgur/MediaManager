import type { SearchInfo } from '../data/queries';
import { usePersonNames } from '../data/personNames';
import { t, type StringKey } from '../i18n/strings';
import { allNames, iso, joinNames, remainingQuery } from '../lib/peopleText';
import { formatNumber } from '../lib/format';
import { useBrowse } from '../state/browse';
import type { SearchKind } from '../state/searchPlan';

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
  useBrowse.getState().pickPerson(personId, remainingQuery(info.people, index, info.otherWords));
}

/** How the server read the search: the names, the other words, and why a list is empty. */
export function SearchReading({
  info,
  search,
  kind = 'results',
  countLabel,
  empty,
  includeWeak = false,
  probableVideos = null,
  confirmedVideos = null,
}: {
  info: SearchInfo | null;
  search: string;
  /** `names`: the list is a normal one and `countLabel` its size. */
  kind?: SearchKind;
  countLabel?: string;
  /** The list shown is empty (for a names-only search the answer here holds one photo at most). */
  empty?: boolean;
  includeWeak?: boolean;
  /** Videos that have all the named people only as guesses (null: not known or not asked). */
  probableVideos?: number | null;
  /** Videos that have all the named people confirmed. */
  confirmedVideos?: number | null;
}) {
  const mediaKind = useBrowse((s) => s.filter.media_kind);
  const setIncludeWeak = useBrowse((s) => s.setIncludeWeak);
  const filterIds = useBrowse((s) => s.filter.person_ids);
  const picked = useBrowse((s) => s.picked);
  // Only the people fixed for an unclear name are part of the reading; people that limit the search are in the heading.
  const fixedIds = (filterIds ?? []).filter((id) => picked.includes(id));
  const idName = usePersonNames(fixedIds);
  if (!info || info.query !== search) return null;
  const ambiguous = info.people.map((p, i) => ({ p, i })).filter(({ p }) => p.personCount > 1);
  const words = info.otherWords.trim();
  const together = info.people.length >= 2 && (empty ?? info.count === 0) && (words === '' || info.status === 'used');
  const meaning = semanticMessage(info);
  // Names from the server's text: a name that fits several people is shown as the words read.
  // People fixed in the filter (for example by picking one for an unclear name) are part of the reading.
  const fixed = fixedIds.map(idName);
  const shown = [...fixed, ...info.people.map((p) => (p.personCount > 1 ? p.text : (p.persons[0]?.name ?? p.text)))];
  const weakOffer = kind === 'results' && !includeWeak && info.weakCount > 0 && info.total < info.limit;
  const noStrong = kind === 'results' && !includeWeak && info.total === 0 && info.weakCount > 0;
  // The words follow the list: photos, videos, or both.
  const noun = mediaKind === 'video' ? 'Videos' : mediaKind === 'image' ? 'People' : 'Mixed';
  const showProbable = kind === 'names' && mediaKind !== 'image' && (probableVideos ?? 0) > 0;
  const showProbableVideos = () => useBrowse.getState().showPeopleGuesses([...fixedIds.map((id) => [id]), ...info.people.map((p) => p.persons.map((x) => x.id))]);
  if (info.people.length === 0 && fixed.length === 0 && !meaning && !weakOffer && !includeWeak) return null;

  return (
    <div className="search-reading" data-testid="search-reading" role="status">
      {shown.length > 0 && (
        <p className="banner info" data-testid="search-read" aria-label={t('searchReadLabel')} title={allNames(shown)} dir="auto">
          {words
            ? t(`searchRead${noun}Words` as StringKey, { names: joinNames(shown), words })
            : kind === 'names' && countLabel
              ? t(`searchRead${noun}Count` as StringKey, { names: joinNames(shown), count: countLabel })
              : t(`searchRead${noun}` as StringKey, { names: joinNames(shown) })}
        </p>
      )}
      {showProbable && (
        <p className="banner info" data-testid="search-probable-videos">
          {confirmedVideos === 0 ? <span dir="auto">{t('searchNoVideoConfirmed', { names: joinNames(shown) })} </span> : null}
          <button type="button" className="probable-link" data-testid="search-probable-link" aria-label={t('searchShowProbableLabel', { names: joinNames(shown) })} onClick={showProbableVideos}>
            {t(probableVideos === 1 ? 'searchProbableVideo_one' : 'searchProbableVideos', { count: formatNumber(probableVideos ?? 0) })} – {t('searchShowProbable')}
          </button>
        </p>
      )}
      {ambiguous.map(({ p, i }) => (
        <div key={`${i}-${p.text}`} className="banner info ambiguous" data-testid="search-ambiguous" role="group" aria-label={t('searchAmbiguousHint')}>
          <strong dir="auto">{t('searchAmbiguous', { name: iso(p.text), count: p.personCount })}</strong>
          <ul className="plain row wrap">
            {p.persons.map((person) => (
              <li key={person.id}>
                <button
                  type="button"
                  data-testid="search-pick"
                  data-person-id={person.id}
                  disabled={(filterIds?.length ?? 0) >= MAX_PEOPLE && !filterIds?.includes(person.id)}
                  aria-label={t('searchPickLabel', { text: iso(p.text), name: iso(person.name) })}
                  onClick={() => pick(info, i, person.id)}
                >
                  <span dir="auto">{t('searchPickPerson', { name: iso(person.name) })}</span>
                </button>
              </li>
            ))}
          </ul>
          {p.personCount > p.persons.length && <span className="hint">…</span>}
        </div>
      ))}
      {together && (
        <p className="banner" data-testid="search-never-together" dir="auto">
          {t(mediaKind === 'video' ? 'searchNeverTogetherVideos' : mediaKind === 'image' ? 'searchNeverTogether' : 'searchNeverTogetherMixed', { names: joinNames(shown) })}{' '}
          <span className="hint">{t(mediaKind === 'video' ? 'searchNeverTogetherHintVideos' : mediaKind === 'image' ? 'searchNeverTogetherHint' : 'searchNeverTogetherHintMixed')}</span>
        </p>
      )}
      {noStrong && (
        <p className="banner" data-testid="search-no-strong">
          {t('searchNoStrong')}
        </p>
      )}
      {(weakOffer || (kind === 'results' && includeWeak)) && (
        <p className="banner info" data-testid="search-weak-bar">
          {includeWeak ? (
            <button type="button" data-testid="search-weak-off" onClick={() => setIncludeWeak(false)}>
              {t('searchWeakHide')}
            </button>
          ) : (
            <button type="button" data-testid="search-weak" onClick={() => setIncludeWeak(true)}>
              {t('searchWeakShow', { count: formatNumber(info.weakCount) })}
            </button>
          )}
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
