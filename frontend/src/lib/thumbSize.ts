import { rowIndexOf, type Row } from './gridRows';

export const THUMB_MIN = 110;
export const THUMB_MAX = 320;
export const THUMB_STEP = 10;
/** One wheel notch (about 100 units) changes the size by this much. */
export const WHEEL_STEP = 20;
const NOTCH = 100;

export function clampThumb(size: number): number {
  const snapped = Math.round(size / THUMB_STEP) * THUMB_STEP;
  return Math.max(THUMB_MIN, Math.min(THUMB_MAX, snapped));
}

/**
 * Ctrl+wheel: wheel up (negative deltaY) makes thumbnails larger. Trackpads send many small
 * deltas, so they are added up and a step is taken at each notch. Returns the new size and the
 * part of the movement not yet used.
 */
export function wheelThumb(size: number, deltaY: number, carry = 0): { size: number; carry: number } {
  const total = carry + deltaY;
  const notches = Math.trunc(total / NOTCH);
  const left = total - notches * NOTCH;
  const next = clampThumb(size - notches * WHEEL_STEP);
  // At a limit the carried movement is dropped, so the first move back responds at once.
  return { size: next, carry: next === clampThumb(size) && notches !== 0 ? 0 : left };
}

function rowHeight(row: Row, cell: number, gap: number, header: number): number {
  return row.kind === 'header' ? header : cell + gap;
}

/** The scrollTop that keeps the row of photo `index` at `offset` pixels below the top edge. */
export function anchoredScrollTop(rows: Row[], index: number, offset: number, cell: number, gap: number, header: number): number {
  const r = rowIndexOf(rows, index);
  if (r < 0) return 0;
  let top = 0;
  for (let i = 0; i < r; i++) top += rowHeight(rows[i]!, cell, gap, header);
  return Math.max(0, top - offset);
}
