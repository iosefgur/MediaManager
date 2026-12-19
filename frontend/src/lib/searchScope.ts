import type { AssetFilter } from '../api/types';
import { isNarrowed, normalizeFilter } from './filter';

/** What a search is limited to (or what could be offered as its limit). One kind is named, the most specific first. */
export type Limit =
  | { kind: 'group'; id: number }
  | { kind: 'set'; id: number }
  | { kind: 'folder'; id: number }
  | { kind: 'people'; ids: number[] }
  | { kind: 'filters' };

/** The filter without the people fixed as part of the search (see `pickPerson`): what really limits it. */
export function limitFilter(filter: AssetFilter, picked: number[]): AssetFilter {
  const out = { ...filter };
  if (out.person_ids) out.person_ids = out.person_ids.filter((id) => !picked.includes(id));
  return normalizeFilter(out);
}

/** The limit a filter puts on a search, or null when it covers all photos. */
export function limitOf(filter: AssetFilter, picked: number[]): Limit | null {
  const f = limitFilter(filter, picked);
  if (!isNarrowed(f)) return null;
  if (f.face_cluster_id !== undefined) return { kind: 'group', id: f.face_cluster_id };
  if (f.set_id !== undefined) return { kind: 'set', id: f.set_id };
  if (f.folder_id !== undefined) return { kind: 'folder', id: f.folder_id };
  if (f.person_ids && f.person_ids.length > 0) return { kind: 'people', ids: f.person_ids };
  return { kind: 'filters' };
}
