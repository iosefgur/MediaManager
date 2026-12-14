export const INTERVALS = [3, 5, 10, 20] as const;

/** A play order for `count` photos: the given order, or a shuffle (Fisher-Yates). */
export function playOrder(count: number, shuffle: boolean, random: () => number = Math.random): number[] {
  const order = Array.from({ length: count }, (_, i) => i);
  if (!shuffle) return order;
  for (let i = order.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1));
    [order[i], order[j]] = [order[j]!, order[i]!];
  }
  return order;
}

/** The position after a step, or null at the end when not looping. */
export function stepPosition(pos: number, count: number, direction: 1 | -1, loop: boolean): number | null {
  if (count <= 0) return null;
  const next = pos + direction;
  if (next >= 0 && next < count) return next;
  return loop ? (next + count) % count : null;
}
