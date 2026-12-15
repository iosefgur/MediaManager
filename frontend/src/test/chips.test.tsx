import { renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import { useFilterChips } from '../components/FilterChips';
import { useBrowse } from '../state/browse';

describe('filter chips in similar photos and duplicates', () => {
  afterEach(() => useBrowse.setState({ mode: 'browse', similarTo: null }));

  it('are hidden in similar photos and come back on return', () => {
    useBrowse.setState({ filter: { favourite: true, face_cluster_id: 4 } });
    expect(renderHook(() => useFilterChips()).result.current.length).toBe(2);
    useBrowse.setState({ mode: 'similar', similarTo: 7 });
    expect(renderHook(() => useFilterChips()).result.current).toEqual([]);
    useBrowse.setState({ mode: 'browse', similarTo: null });
    expect(renderHook(() => useFilterChips()).result.current.length).toBe(2);
  });

  it('keep only the way out in duplicates', () => {
    useBrowse.setState({ filter: { favourite: true }, mode: 'duplicates' });
    expect(renderHook(() => useFilterChips()).result.current.map((c) => c.id)).toEqual(['dups']);
  });
});
