/** How far (in rows) a group may have moved and still count as "in the same place". */
export const NEAR = 4;

/**
 * Which of the groups that were first in view is still the place to hold on to after the list changed:
 * the first one that still exists and is still followed by the neighbours it had (some may be gone, so
 * they may be closer, but not further away). A group that was re-sorted elsewhere is never followed.
 * Returns its ID, or null when none qualifies.
 */
export function pickAnchor(was: readonly number[], now: readonly number[]): number | null {
  const at = new Map(now.map((id, i) => [id, i]));
  for (let k = 0; k < was.length; k++) {
    const idx = at.get(was[k]!);
    if (idx === undefined) continue;
    let ok = true;
    for (let j = k + 1; j < was.length; j++) {
      const next = at.get(was[j]!);
      if (next === undefined) continue;
      const gap = next - idx;
      ok = gap >= 1 && gap <= j - k + NEAR;
      break;
    }
    if (ok) return was[k]!;
  }
  return null;
}

/**
 * Where the keyboard focus goes after an answer to the group `id` that stood at `oldIndex`: the group
 * itself when it is still about there (a No that left it in place), else whatever now stands at the old
 * place (a named group is gone, a rejected one was sorted away). -1 when the list is empty.
 */
export function focusIndexAfter(id: number, oldIndex: number, now: readonly number[]): number {
  if (now.length === 0) return -1;
  const idx = now.indexOf(id);
  if (idx >= 0 && Math.abs(idx - oldIndex) <= NEAR) return idx;
  return Math.min(Math.max(0, oldIndex), now.length - 1);
}

/**
 * Where the scroll position goes after the list changed. At the top (`prevTop` about 0) the list stays at the top:
 * the next card takes the place of the one that left, whatever the browser or the virtual list did meanwhile.
 * Elsewhere the held-on-to group (`anchored`: the position that keeps it in place, or null for none) decides.
 * Returns null when nothing needs to be written.
 */
export function scrollTargetAfterChange(prevTop: number, now: number, anchored: number | null): number | null {
  if (prevTop <= 1) return Math.abs(now) > 1 ? 0 : null;
  if (anchored === null) return null;
  return Math.abs(anchored - now) > 1 ? anchored : null;
}

/** Whether a row (by the list's own positions) lies at least partly in the visible part of the scroller. */
export function rowInView(start: number, end: number, top: number, height: number, padStart: number): boolean {
  return end > top + padStart && start < top + height;
}
