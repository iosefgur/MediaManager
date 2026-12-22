import { usePersonNames } from '../data/personNames';
import { useTagNames } from '../data/tagNames';
import { t } from '../i18n/strings';
import { useBrowse } from '../state/browse';
import { useGroupCounts } from '../state/faceGroups';

const NO_TAGS: number[] = [];

interface Chip {
  id: string;
  text: string;
  remove: () => void;
}

/** The filters that are on, each with a way to take it off. */
export function useFilterChips(): Chip[] {
  const filter = useBrowse((s) => s.filter);
  const mode = useBrowse((s) => s.mode);
  const patch = useBrowse((s) => s.patchFilter);
  const unset = useBrowse((s) => s.unsetFilter);
  const setMode = useBrowse((s) => s.setMode);
  const tagIds = filter.tag_ids ?? NO_TAGS;
  const nameOf = useTagNames(tagIds);
  const personIds = filter.person_ids ?? NO_TAGS;
  const personName = usePersonNames(personIds);

  const groupId = filter.face_cluster_id;
  const groupCount = useGroupCounts((s) => (groupId === undefined ? undefined : s.counts[groupId]));

  const chips: Chip[] = [];
  // Similar photos and duplicates ignore the filters: their chips would only mislead. The filters stay set and come back with the normal view.
  if (mode === 'similar') return chips;
  if (mode === 'duplicates') return [{ id: 'dups', text: t('duplicatesTitle'), remove: () => setMode('browse') }];
  if (groupId !== undefined) {
    chips.push({ id: 'group', text: groupCount === undefined ? t('groupChipPlain') : t('groupChip', { count: groupCount }), remove: () => unset('face_cluster_id') });
  }
  if (filter.media_kind === 'image' || filter.media_kind === 'video') chips.push({ id: 'media', text: t(filter.media_kind === 'image' ? 'mediaKindChip_image' : 'mediaKindChip_video'), remove: () => unset('media_kind') });
  if (filter.found_by_scans) chips.push({ id: 'scans', text: t('scanFoundTitle'), remove: () => unset('found_by_scans') });
  if (filter.taken_from || filter.taken_to) {
    chips.push({ id: 'dates', text: `${filter.taken_from ?? '…'} – ${filter.taken_to ?? '…'}`, remove: () => unset('taken_from', 'taken_to') });
  }
  if (filter.undated) chips.push({ id: 'undated', text: t('undatedOnly'), remove: () => unset('undated') });
  if (filter.camera_model) chips.push({ id: 'camera', text: filter.camera_model, remove: () => unset('camera_model') });
  if (filter.min_rating) chips.push({ id: 'rating', text: `${'★'.repeat(filter.min_rating)}+`, remove: () => unset('min_rating') });
  if (filter.has_location !== undefined) chips.push({ id: 'gps', text: filter.has_location ? t('gpsYes') : t('gpsNo'), remove: () => unset('has_location') });
  if (filter.favourite) chips.push({ id: 'fav', text: `♥ ${t('favouritesOnly')}`, remove: () => unset('favourite') });
  if (filter.unreadable) chips.push({ id: 'unreadable', text: t('unreadableOnly'), remove: () => unset('unreadable') });
  for (const id of tagIds) chips.push({ id: `tag${id}`, text: nameOf(id), remove: () => patch({ tag_ids: tagIds.filter((x) => x !== id) }) });
  for (const id of personIds) chips.push({ id: `person${id}`, text: personName(id), remove: () => patch({ person_ids: personIds.filter((x) => x !== id) }) });
  return chips;
}

/** Small chips for the filters that are on, each with a way to take it off. */
export function FilterChips() {
  const chips = useFilterChips();
  if (chips.length === 0) return null;

  return (
    <ul className="chips bar-chips" aria-label={t('activeFilters')} data-testid="filter-chips">
      {chips.map((c) => (
        <li key={c.id} className="chip" dir="auto" data-testid={`filter-chip-${c.id}`}>
          <span>{c.text}</span>
          <button type="button" aria-label={t('removeFilter', { name: c.text })} onClick={c.remove}>
            ×
          </button>
        </li>
      ))}
    </ul>
  );
}
