import { create } from 'zustand';

interface SelectionState {
  ids: Set<number>;
  anchor: number | null;
  /** Item with the keyboard cursor (an index in the loaded list). */
  cursor: number;
  toggle: (id: number, index: number) => void;
  only: (id: number, index: number) => void;
  range: (ids: number[], index: number) => void;
  selectAll: (ids: number[]) => void;
  clear: () => void;
  setCursor: (index: number) => void;
}

export const useSelection = create<SelectionState>((set, get) => ({
  ids: new Set(),
  anchor: null,
  cursor: 0,
  toggle: (id, index) =>
    set((s) => {
      const ids = new Set(s.ids);
      if (ids.has(id)) ids.delete(id);
      else ids.add(id);
      return { ids, anchor: index, cursor: index };
    }),
  only: (id, index) => set({ ids: new Set([id]), anchor: index, cursor: index }),
  range: (list, index) => {
    const { anchor, ids } = get();
    const from = anchor ?? index;
    const [a, b] = from < index ? [from, index] : [index, from];
    const next = new Set(ids);
    for (let i = a; i <= b; i++) {
      const id = list[i];
      if (id !== undefined) next.add(id);
    }
    set({ ids: next, cursor: index });
  },
  selectAll: (ids) => set({ ids: new Set(ids) }),
  clear: () => set({ ids: new Set(), anchor: null }),
  setCursor: (cursor) => set({ cursor }),
}));
