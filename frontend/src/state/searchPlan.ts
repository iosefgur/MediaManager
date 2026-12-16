import { create } from 'zustand';

/**
 * What the committed search turned into (set by the library): `reading` while the names are being
 * read, `names` for a search of names only (a normal date-ordered list, like a folder), `results` for
 * ranked search results, `none` without a search.
 */
export type SearchKind = 'none' | 'reading' | 'names' | 'results';

export const useSearchPlan = create<{ kind: SearchKind }>(() => ({ kind: 'none' }));
