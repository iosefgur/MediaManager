import { describe, expect, it } from 'vitest';

import { focusIndexAfter, pickAnchor, rowInView, scrollTargetAfterChange } from '../lib/listAnchor';

describe('holding on to the first visible group', () => {
  it('keeps the first one when nothing around it changed, also when more groups are appended', () => {
    expect(pickAnchor([10, 11, 12, 13], [9, 10, 11, 12, 13, 14, 15])).toBe(10);
  });

  it('takes the next one when the first was named, and when a block above was removed', () => {
    expect(pickAnchor([10, 11, 12], [11, 12, 13])).toBe(11);
    expect(pickAnchor([10, 11, 12, 13, 14, 15], [14, 15, 16, 17])).toBe(14);
  });

  it('never follows a group that was sorted far away', () => {
    const now = [11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 10];
    expect(pickAnchor([10, 11, 12, 13], now)).toBe(11);
  });

  it('gives nothing when none is left', () => {
    expect(pickAnchor([1, 2, 3], [7, 8, 9])).toBeNull();
    expect(pickAnchor([], [7])).toBeNull();
  });
});

describe('where the focus goes after an answer', () => {
  const ids = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
  it('stays on a group that is still about there (a No with the next suggestion)', () => {
    expect(focusIndexAfter(3, 2, ids)).toBe(2);
    expect(focusIndexAfter(3, 3, ids)).toBe(2);
  });
  it('goes to what stands at the old place when the group was named', () => {
    expect(focusIndexAfter(99, 4, [1, 2, 3, 4, 6, 7])).toBe(4);
  });
  it('goes to what stands at the old place when the group was sorted far away', () => {
    expect(focusIndexAfter(3, 2, [1, 2, 4, 5, 6, 7, 8, 9, 10, 11, 12, 3])).toBe(2);
  });
  it('takes the last one when it was the last, and nothing when the list is empty', () => {
    expect(focusIndexAfter(99, 5, [1, 2, 3])).toBe(2);
    expect(focusIndexAfter(99, 5, [])).toBe(-1);
  });
});

describe('the scroll position after a change', () => {
  it('stays at the top when the user was at the top, whatever the anchor says', () => {
    expect(scrollTargetAfterChange(0, 0, null)).toBeNull();
    expect(scrollTargetAfterChange(0, 0, 0)).toBeNull();
    // A group was sorted away and the browser or the virtual list moved the view by one card.
    expect(scrollTargetAfterChange(0, 108, 108)).toBe(0);
    expect(scrollTargetAfterChange(1, 216, 324)).toBe(0);
  });

  it('follows the anchor elsewhere, and writes nothing when it is already right', () => {
    expect(scrollTargetAfterChange(3200, 3200, 3200)).toBeNull();
    expect(scrollTargetAfterChange(3200, 3200.5, 3200)).toBeNull();
    expect(scrollTargetAfterChange(3200, 3470, 3200)).toBe(3200);
    expect(scrollTargetAfterChange(3200, 3200, null)).toBeNull();
  });

  it('knows whether a row is in view', () => {
    expect(rowInView(100, 200, 0, 800, 0)).toBe(true);
    expect(rowInView(900, 1000, 0, 800, 0)).toBe(false);
    expect(rowInView(100, 150, 120, 800, 60)).toBe(false);
    expect(rowInView(100, 250, 120, 800, 60)).toBe(true);
  });
});
