/** People with most photos first. Ties keep the order the server gave (by name), then the id. */
export function byAppearances<T extends { id: number; photo_count: number }>(people: readonly T[]): T[] {
  return people
    .map((p, i) => ({ p, i }))
    .sort((a, b) => b.p.photo_count - a.p.photo_count || a.i - b.i || a.p.id - b.p.id)
    .map((x) => x.p);
}
