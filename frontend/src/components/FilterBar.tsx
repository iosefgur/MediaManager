import type { AssetSort, Tag } from '../api/types';
import { tagNames, useTagNames } from '../data/tagNames';
import { t, type StringKey } from '../i18n/strings';
import { isNarrowed } from '../lib/filter';
import { MEDIA_KINDS, mediaKindOf } from '../lib/video';
import { useBrowse, type SearchSort } from '../state/browse';
import { useSearchPlan } from '../state/searchPlan';
import { TagPicker } from './TagPicker';

/** Why the sort cannot be chosen in this view, or undefined when it can. */
export function sortDisabledReason(mode: string, search: string): string | undefined {
  if (mode === 'similar') return t('reasonSortSimilar');
  if (mode === 'duplicates') return t('reasonSortDuplicates');
  if (search) return t('reasonSortSearch');
  return undefined;
}

/** Orders of search results: newest and oldest first, or by match. */
export const SEARCH_SORTS: SearchSort[] = ['taken_desc', 'taken_asc', 'best'];

export const SORTS: AssetSort[] = ['taken_desc', 'taken_asc', 'added_desc', 'name_asc'];

const NO_TAGS: number[] = [];

/** Class for a control whose value differs from its default; the style sheet gives it an accent. */
const on = (isSet: boolean, joined = false): string => (isSet ? `${joined ? ' ' : ''}set` : '');

export function FilterBar() {
  const filter = useBrowse((s) => s.filter);
  const sort = useBrowse((s) => s.sort);
  const mode = useBrowse((s) => s.mode);
  const patch = useBrowse((s) => s.patchFilter);
  const unset = useBrowse((s) => s.unsetFilter);
  const clear = useBrowse((s) => s.clearFilters);
  const setSort = useBrowse((s) => s.setSort);
  const setMode = useBrowse((s) => s.setMode);
  const tagIds = filter.tag_ids ?? NO_TAGS;
  const inSet = filter.set_id !== undefined;
  const search = useBrowse((s) => s.search);
  const kind = useSearchPlan((s) => s.kind);
  const searchSort = useBrowse((s) => s.searchSort);
  const setSearchSort = useBrowse((s) => s.setSearchSort);
  const sortReason = sortDisabledReason(mode, kind === 'reading' ? search : '');

  const nameOf = useTagNames(tagIds);

  function addTag(tag: Tag) {
    tagNames.set(tag.id, tag.name);
    if (!tagIds.includes(tag.id)) patch({ tag_ids: [...tagIds, tag.id] });
  }

  return (
    <section className="filters" aria-label={t('filters')}>
      <div className="filter-grid">
        <label className={on(!!filter.taken_from)}>
          {t('dateFrom')}
          <input type="date" value={filter.taken_from ?? ''} onChange={(e) => patch({ taken_from: e.target.value || undefined, undated: false })} />
        </label>
        <label className={on(!!filter.taken_to)}>
          {t('dateTo')}
          <input type="date" value={filter.taken_to ?? ''} onChange={(e) => patch({ taken_to: e.target.value || undefined, undated: false })} />
        </label>
        <label className={on(!!filter.camera_model)}>
          {t('camera')}
          <input dir="auto" value={filter.camera_model ?? ''} onChange={(e) => patch({ camera_model: e.target.value || undefined })} />
        </label>
        <label className={on(!!filter.min_rating)}>
          {t('minRating')}
          <select value={filter.min_rating ?? ''} onChange={(e) => patch({ min_rating: e.target.value ? Number(e.target.value) : undefined })}>
            <option value="">{t('anyRating')}</option>
            {[1, 2, 3, 4, 5].map((n) => (
              <option key={n} value={n}>
                {'★'.repeat(n)}
              </option>
            ))}
          </select>
        </label>
        <label className={on(filter.has_location !== undefined)}>
          {t('gps')}
          <select
            value={filter.has_location === undefined ? '' : String(filter.has_location)}
            onChange={(e) => patch({ has_location: e.target.value === '' ? undefined : e.target.value === 'true' })}
          >
            <option value="">{t('gpsAny')}</option>
            <option value="true">{t('gpsYes')}</option>
            <option value="false">{t('gpsNo')}</option>
          </select>
        </label>
        <label className={on((kind === 'results' ? searchSort !== 'taken_desc' : sort !== 'taken_desc') && !sortReason)} title={sortReason}>
          {t('sort')}
          {kind === 'results' ? (
            <select value={searchSort} data-testid="search-sort" onChange={(e) => setSearchSort(e.target.value as SearchSort)}>
              {SEARCH_SORTS.map((s) => (
                <option key={s} value={s}>
                  {t(`sort_${s}` as StringKey)}
                </option>
              ))}
            </select>
          ) : (
            <select value={sort} disabled={!!sortReason} aria-describedby={sortReason ? 'sort-reason' : undefined} onChange={(e) => setSort(e.target.value as AssetSort)}>
              {(inSet ? (['set_order', ...SORTS] as AssetSort[]) : SORTS).map((s) => (
                <option key={s} value={s}>
                  {t(`sort_${s}` as StringKey)}
                </option>
              ))}
            </select>
          )}
          {sortReason && (
            <span id="sort-reason" className="hint">
              {sortReason}
            </span>
          )}
        </label>
        <div className="kind-group" role="group" aria-label={t('mediaKindLabel')} data-testid="media-kind">
          {MEDIA_KINDS.map((k) => (
            <button
              key={k}
              type="button"
              data-testid={`media-kind-${k}`}
              aria-pressed={mediaKindOf(filter) === k}
              onClick={() => (k === 'all' ? unset('media_kind') : patch({ media_kind: k }))}
            >
              {t(`mediaKind_${k}` as StringKey)}
            </button>
          ))}
        </div>
        <div className="checks">
          <label className={`check${on(!!filter.favourite, true)}`}>
            <input type="checkbox" checked={!!filter.favourite} onChange={(e) => (e.target.checked ? patch({ favourite: true }) : unset('favourite'))} />
            {t('favouritesOnly')}
          </label>
          <label className={`check${on(!!filter.undated, true)}`}>
            <input type="checkbox" checked={!!filter.undated} onChange={(e) => (e.target.checked ? patch({ undated: true, taken_from: undefined, taken_to: undefined }) : unset('undated'))} />
            {t('undatedOnly')}
          </label>
          <label className={`check${on(!!filter.unreadable, true)}`}>
            <input type="checkbox" checked={!!filter.unreadable} onChange={(e) => (e.target.checked ? patch({ unreadable: true }) : unset('unreadable'))} />
            {t('unreadableOnly')}
          </label>
          <label className={`check${on(mode === 'duplicates', true)}`}>
            <input type="checkbox" checked={mode === 'duplicates'} onChange={(e) => setMode(e.target.checked ? 'duplicates' : 'browse')} />
            {t('duplicatesOn')}
          </label>
        </div>
      </div>
      <div className={`tag-filter${tagIds.length > 0 ? ' set' : ''}`}>
        <span id="tag-filter-label">{t('tagsFilter')}</span>
        <ul aria-labelledby="tag-filter-label" className="chips">
          {tagIds.map((id) => (
            <li key={id} className="chip" dir="auto">
              {nameOf(id)}
              <button type="button" aria-label={t('removeFilter', { name: nameOf(id) })} onClick={() => patch({ tag_ids: tagIds.filter((x) => x !== id) })}>
                ×
              </button>
            </li>
          ))}
        </ul>
        <TagPicker label={t('tagFilterAdd')} placeholder={t('tagFilterAdd')} onPick={addTag} skipIds={tagIds} />
        {isNarrowed(filter) && (
          <button type="button" onClick={clear}>
            {t('filtersClear')}
          </button>
        )}
      </div>
    </section>
  );
}
