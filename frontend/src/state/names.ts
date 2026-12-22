import { create } from 'zustand';

/** Names of folders and sets seen so far, so the title bar can show where the person is. */
interface NamesState {
  folders: Record<number, { name: string; parent: number | null; hasChildren?: boolean; sourceId?: number; root?: boolean }>;
  /** How many sources the top level of the folder tree lists (the source level shows from two). */
  sourceCount: number;
  sets: Record<number, string>;
  addFolders: (items: { id: number; name: string; parent_id?: number | null; folder_count?: number; source_id?: number; relative_path?: string }[]) => void;
  setSourceCount: (n: number) => void;
  addSets: (items: { id: number; name: string }[]) => void;
}

export const useNames = create<NamesState>((set) => ({
  folders: {},
  sets: {},
  sourceCount: 1,
  setSourceCount: (sourceCount) => set({ sourceCount }),
  addFolders: (items) =>
    set((s) => {
      const folders = { ...s.folders };
      for (const f of items) folders[f.id] = { name: f.name, parent: f.parent_id ?? null, ...(f.folder_count !== undefined ? { hasChildren: f.folder_count > 0 } : {}), ...(f.source_id !== undefined ? { sourceId: f.source_id } : {}), ...((f.parent_id ?? null) === null && f.relative_path === '' ? { root: true } : {}) };
      return { folders };
    }),
  addSets: (items) =>
    set((s) => {
      const sets = { ...s.sets };
      for (const x of items) sets[x.id] = x.name;
      return { sets };
    }),
}));

/**
 * The folder names from the top down: ["2019", "06", "14"]. A missing ancestor is skipped. The source's
 * root folder is left out (so dates read the same with any number of sources), unless it is the folder itself.
 */
export function folderTrail(folders: NamesState['folders'], id: number): string[] {
  const out: string[] = [];
  let at: number | null = id;
  for (let guard = 0; at !== null && guard < 20; guard++) {
    const f: { name: string; parent: number | null; root?: boolean } | undefined = folders[at];
    if (!f) break;
    if (!f.root || at === id) out.unshift(f.name);
    at = f.parent;
  }
  return out;
}

/** The path to show: with two or more sources the source name comes first. */
export function folderPath(folders: NamesState['folders'], id: number, sourceCount: number): string[] {
  const trail = folderTrail(folders, id);
  if (sourceCount < 2) return trail;
  let at: number | null = id;
  for (let guard = 0; at !== null && guard < 20; guard++) {
    const f: { name: string; parent: number | null; root?: boolean } | undefined = folders[at];
    if (!f) return trail;
    if (f.root) return at === id ? trail : [f.name, ...trail];
    at = f.parent;
  }
  return trail;
}

/** The source a folder belongs to, if known. */
export function folderSource(folders: NamesState['folders'], id: number): number | undefined {
  return folders[id]?.sourceId;
}

/** The name of a source, from its root folder (known once the folder tree has loaded). */
export function sourceName(folders: NamesState['folders'], sourceId: number): string | undefined {
  for (const f of Object.values(folders)) if (f.root && f.sourceId === sourceId) return f.name;
  return undefined;
}
