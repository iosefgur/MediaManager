import { create } from 'zustand';

/** Face counts of the groups shown, for the chip and the title (the filter holds only the ID). */
export const useGroupCounts = create<{ counts: Record<number, number> }>(() => ({ counts: {} }));

export function rememberGroupCount(id: number, count: number): void {
  useGroupCounts.setState((s) => (s.counts[id] === count ? s : { counts: { ...s.counts, [id]: count } }));
}

let deciding: number | null = null;
/** While a group is being named or ignored, the rebuilt-groups event is expected and must not drop the view. */
export function beginDecision(id: number): void {
  deciding = id;
}
export function endDecision(): void {
  deciding = null;
}
export function isDeciding(id: number): boolean {
  return deciding === id;
}
