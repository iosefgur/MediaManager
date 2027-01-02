/** Face crop sizes in the People panel: one for the group list, one for the pages of faces. */
export interface SizeRange {
  min: number;
  max: number;
  /** Sizes snap to a multiple of this. */
  step: number;
  /** One wheel notch (about 100 units) changes the size by this much. */
  wheel: number;
}

export const LIST_FACE: SizeRange & { initial: number } = { min: 48, max: 160, step: 4, wheel: 8, initial: 48 };
export const PAGE_FACE: SizeRange & { initial: number } = { min: 80, max: 256, step: 4, wheel: 16, initial: 80 };

const NOTCH = 100;

export function clampSize(range: SizeRange, size: number): number {
  const snapped = Math.round(size / range.step) * range.step;
  return Math.max(range.min, Math.min(range.max, snapped));
}

/** Ctrl+wheel, as for photo thumbnails: wheel up (negative deltaY) is larger; trackpad deltas add up to notches. */
export function wheelSize(range: SizeRange, size: number, deltaY: number, carry = 0): { size: number; carry: number } {
  const total = carry + deltaY;
  const notches = Math.trunc(total / NOTCH);
  const left = total - notches * NOTCH;
  const next = clampSize(range, size - notches * range.wheel);
  return { size: next, carry: next === clampSize(range, size) && notches !== 0 ? 0 : left };
}

/** Row height of the group list for a face size: the card (face, padding, border) and the gap below it. */
export function groupRowHeight(face: number): number {
  return face + 16;
}

/** The face size to draw on a page: the chosen one, but never wider than the grid (its cell adds 4 px). */
export function shownFaceSize(chosen: number, gridWidth: number): number {
  return gridWidth > 0 ? Math.max(16, Math.min(chosen, gridWidth - 4)) : chosen;
}

/**
 * How many sample faces to draw: only whole faces that fit next to the count (at least 1, at most `available`).
 * `width` is the list width; the card keeps about 80 px for padding, the gap and the count. With no layout (0) it is 4.
 */
export function sampleCount(width: number, face: number, available: number): number {
  const fit = width > 0 ? Math.max(1, Math.floor((width - 80 + 3) / (face + 3))) : 4;
  return Math.max(0, Math.min(available, fit));
}
