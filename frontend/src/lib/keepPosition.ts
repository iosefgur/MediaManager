import type { AssetSummary } from '../api/types';
import type { Row } from './gridRows';
import { rowSpan } from './justified';

/** The first photo row at or below the top edge, and how far its top is below that edge (negative: above). */
export interface Anchor {
  id: number;
  offset: number;
}

/** Remember which photo is at the top of the view, so it can be put back after photos are added above it. */
export function captureAnchor(rows: Row[], items: AssetSummary[], scrollTop: number, cell: number, gap: number, header: number): Anchor | null {
  let top = 0;
  for (const row of rows) {
    const span = rowSpan(row, cell, gap, header);
    if (row.kind === 'photos' && top + span > scrollTop) {
      const item = items[row.start];
      return item ? { id: item.id, offset: top - scrollTop } : null;
    }
    top += span;
  }
  return null;
}

/** The scrollTop that puts the anchor photo's row back where it was; null if the photo is no longer listed. */
export function restoreAnchor(rows: Row[], items: AssetSummary[], anchor: Anchor, cell: number, gap: number, header: number): number | null {
  const index = items.findIndex((i) => i.id === anchor.id);
  if (index < 0) return null;
  let top = 0;
  for (const row of rows) {
    if (row.kind === 'photos' && index >= row.start && index < row.start + row.count) return Math.max(0, top - anchor.offset);
    top += rowSpan(row, cell, gap, header);
  }
  return null;
}
