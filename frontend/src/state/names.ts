import { create } from 'zustand';

/** Names of folders and sets seen so far, so the title bar can show where the person is. */
interface NamesState {
  folders: Record<number, { name: string; parent: number | null; hasChildren?: boolean }>;
  sets: Record<number, string>;
  addFolders: (items: { id: number; name: string; parent_id?: number | null; folder_count?: number }[]) => void;
  addSets: (items: { id: number; name: string }[]) => void;
}

export const useNames = create<NamesState>((set) => ({
  folders: {},
  sets: {},
  addFolders: (items) =>
    set((s) => {
      const folders = { ...s.folders };
      for (const f of items) folders[f.id] = { name: f.name, parent: f.parent_id ?? null, ...(f.folder_count !== undefined ? { hasChildren: f.folder_count > 0 } : {}) };
      return { folders };
    }),
  addSets: (items) =>
    set((s) => {
      const sets = { ...s.sets };
      for (const x of items) sets[x.id] = x.name;
      return { sets };
    }),
}));

/** The folder names from the top down: ["2019", "06", "14"]. A missing ancestor is skipped. */
export function folderTrail(folders: NamesState['folders'], id: number): string[] {
  const out: string[] = [];
  let at: number | null = id;
  for (let guard = 0; at !== null && guard < 20; guard++) {
    const f: { name: string; parent: number | null } | undefined = folders[at];
    if (!f) break;
    out.unshift(f.name);
    at = f.parent;
  }
  return out;
}
