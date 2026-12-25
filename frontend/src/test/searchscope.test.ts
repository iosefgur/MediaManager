import { beforeEach, describe, expect, it } from 'vitest';

import { DEFAULT_FILTER } from '../lib/filter';
import { limitOf } from '../lib/searchScope';
import { useBrowse } from '../state/browse';

const b = () => useBrowse.getState();
beforeEach(() => useBrowse.setState({ filter: { ...DEFAULT_FILTER }, sort: 'taken_desc', search: '', searchSort: 'taken_desc', includeWeak: false, before: null, picked: [], mode: 'browse', similarTo: null }));

describe('a new search covers all photos', () => {
  const choose: [string, () => void, object][] = [
    ['a person', () => b().showPerson(3), { kind: 'people', ids: [3] }],
    ['a group', () => b().showGroup(7), { kind: 'group', id: 7 }],
    ['a folder', () => b().chooseFolder(2), { kind: 'folder', id: 2 }],
    ['a set', () => b().openSet(4), { kind: 'set', id: 4 }],
    ['a date filter', () => b().patchFilter({ taken_from: '2020-01-01', favourite: true }), { kind: 'filters' }],
  ];
  for (const [name, pick, offered] of choose) {
    it(`after ${name}: the filter is dropped and the selection is offered`, () => {
      pick();
      const sortBefore = b().sort;
      b().setSearch('fossils');
      expect(b().filter).toEqual({ versions: 'latest', media_kind: 'image' });
      expect(b().sort).toBe('taken_desc');
      expect(limitOf(b().before!.filter, [])).toEqual(offered);
      expect(b().before!.sort).toBe(sortBefore);
      b().searchInScope();
      expect(limitOf(b().filter, b().picked)).toEqual(offered);
      b().searchAll();
      expect(b().filter).toEqual({ versions: 'latest', media_kind: 'image' });
      expect(b().before).not.toBeNull();
      expect(b().search).toBe('fossils');
    });
  }

  it('the same text changes nothing; a new text drops the limit and offers it', () => {
    b().chooseFolder(2);
    b().setSearch('a');
    b().searchInScope();
    b().setSearch('a');
    expect(b().filter.folder_id).toBe(2);
    b().setSearch('b');
    expect(b().filter).toEqual({ versions: 'latest', media_kind: 'image' });
    expect(b().before!.filter.folder_id).toBe(2);
  });

  it('filters set during a search stay until a new text, and then become the offered scope', () => {
    b().setSearch('a');
    b().patchFilter({ min_rating: 3 });
    expect(b().filter.min_rating).toBe(3);
    b().setSearch('b');
    expect(b().filter).toEqual({ versions: 'latest', media_kind: 'image' });
    expect(b().before!.filter.min_rating).toBe(3);
  });

  it('clearing returns to the earlier selection, or keeps the filters when there was none', () => {
    b().openSet(4);
    b().setSearch('a');
    expect(b().sort).toBe('taken_desc');
    b().setSearch('');
    expect([b().filter.set_id, b().sort, b().before]).toEqual([4, 'set_order', null]);
    b().showAll();
    b().setSearch('a');
    b().patchFilter({ min_rating: 3 });
    b().setSearch('');
    expect(b().filter.min_rating).toBe(3);
  });

  it('a picked person is part of the search, not a limit; earlier picks stay', () => {
    b().showGroup(7);
    b().setSearch('x, y, z');
    b().pickPerson(1, 'y, z');
    b().pickPerson(2, 'z');
    expect(b().filter).toEqual({ versions: 'latest', media_kind: 'image', person_ids: [1, 2] });
    expect(b().picked).toEqual([1, 2]);
    expect(limitOf(b().filter, b().picked)).toBeNull();
    expect(b().before!.filter.face_cluster_id).toBe(7);
    b().searchInScope();
    expect(b().filter).toEqual({ versions: 'latest', media_kind: 'image', face_cluster_id: 7, person_ids: [1, 2] });
    b().searchAll();
    expect(b().filter).toEqual({ versions: 'latest', media_kind: 'image', person_ids: [1, 2] });
    b().setSearch('new');
    expect(b().picked).toEqual([]);
  });

  it('a group that is gone leaves the search and drops the offered group', () => {
    b().showGroup(7);
    b().setSearch('a');
    b().dropGroup(false);
    expect([b().search, b().before]).toEqual(['a', null]);
    b().showGroup(8);
    b().dropGroup(false);
    expect([b().search, b().filter]).toEqual(['', { versions: 'latest', media_kind: 'image' }]);
  });
});
