import { usePersonNames } from '../data/personNames';
import { t } from '../i18n/strings';
import { iso, joinNames } from '../lib/peopleText';
import { limitOf, type Limit } from '../lib/searchScope';
import { useBrowse } from '../state/browse';
import { folderPath, useNames } from '../state/names';

interface Scope {
  /** The search is limited (by the offered scope, or by something chosen during it). */
  limited: boolean;
  /** The heading of the result list, with the limit when there is one. */
  heading: string | null;
  /** The button that runs the same search inside the selection from before it. */
  offer: string | null;
}

function ids(limit: Limit | null): number[] {
  return limit?.kind === 'people' ? limit.ids : [];
}

/** Where a search looks: all photos, or inside a folder, person, set or group. Names are the ones already known here. */
export function useSearchScope(): Scope {
  const search = useBrowse((s) => s.search);
  const mode = useBrowse((s) => s.mode);
  const filter = useBrowse((s) => s.filter);
  const picked = useBrowse((s) => s.picked);
  const before = useBrowse((s) => s.before);
  const folders = useNames((s) => s.folders);
  const sourceCount = useNames((s) => s.sourceCount);
  const sets = useNames((s) => s.sets);
  const on = !!search && mode === 'browse';
  const limit = on ? limitOf(filter, picked) : null;
  const offered = on && !limit && before ? limitOf(before.filter, []) : null;
  const personName = usePersonNames([...ids(limit), ...ids(offered)]);
  if (!on) return { limited: false, heading: null, offer: null };

  const folderName = (id: number) => {
    const trail = folderPath(folders, id, sourceCount);
    return trail.length > 0 ? trail.join(' › ') : null;
  };
  const names = (l: { ids: number[] }) => joinNames(l.ids.map(personName));
  const query = iso(search);

  let heading: string;
  if (!limit) heading = t('searchResultsFor', { query: search });
  else if (limit.kind === 'group') heading = t('searchLimitGroup', { query });
  else if (limit.kind === 'set') heading = sets[limit.id] ? t('searchLimitSet', { query, name: iso(sets[limit.id]!) }) : t('searchLimitSetPlain', { query });
  else if (limit.kind === 'folder') {
    const name = folderName(limit.id);
    heading = name ? t('searchLimitFolder', { query, name: iso(name) }) : t('searchLimitFolderPlain', { query });
  } else if (limit.kind === 'people') heading = t('searchLimitPeople', { query, names: names(limit) });
  else heading = t('searchLimitFilters', { query });

  let offer: string | null = null;
  if (offered) {
    if (offered.kind === 'group') offer = t('searchOnlyGroup');
    else if (offered.kind === 'set') offer = sets[offered.id] ? t('searchOnlySet', { name: iso(sets[offered.id]!) }) : t('searchOnlySetPlain');
    else if (offered.kind === 'folder') {
      const name = folderName(offered.id);
      offer = name ? t('searchOnlyFolderNamed', { name: iso(name) }) : t('searchOnlyFolder');
    } else if (offered.kind === 'people') offer = t('searchOnlyPeople', { names: names(offered) });
    else offer = t('searchOnlyFilter');
  }
  return { limited: !!limit, heading, offer };
}

/** The button that widens or narrows the search; it sits above the results. */
export function SearchScopeBar() {
  const { limited, offer } = useSearchScope();
  const searchAll = useBrowse((s) => s.searchAll);
  const searchInScope = useBrowse((s) => s.searchInScope);
  if (!limited && !offer) return null;
  return (
    <div className="search-scope" role="group" aria-label={t('searchScopeLabel')} data-testid="search-scope">
      {limited ? (
        <button type="button" data-testid="search-all-photos" onClick={searchAll}>
          <span dir="auto">{t('searchAllPhotos')}</span>
        </button>
      ) : (
        <button type="button" data-testid="search-only-scope" onClick={searchInScope}>
          <span dir="auto">{offer}</span>
        </button>
      )}
    </div>
  );
}
