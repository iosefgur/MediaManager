import { create } from 'zustand';

/** The people the list on screen was asked for (filter and names read from a search); tiles use them to mark guesses. */
export const useGuessPeople = create<{ ids: number[] }>(() => ({ ids: [] }));

export function setGuessPeople(ids: number[]): void {
  const have = useGuessPeople.getState().ids;
  if (have.length === ids.length && have.every((x, i) => x === ids[i])) return;
  useGuessPeople.setState({ ids });
}
