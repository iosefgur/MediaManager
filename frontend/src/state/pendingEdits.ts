import { create } from 'zustand';

/** Edited photos that could not be saved to the library yet (it is read-only) and wait for later. */
export interface PendingEdit {
  id: string;
  userId: number;
  assetId: number;
  /** The original photo's file name, for the list. */
  photoName: string;
  /** Short id of the editor, sent as `tool`. */
  tool: string;
  toolName: string;
  /** File in the app's pending folder. */
  path: string;
  fileName: string;
  size: number;
  createdAt: string;
}

export const PENDING_KEY = 'mm.pendingEdits.v1';

/** Read the stored list, dropping anything that is not a complete entry. */
export function parsePending(text: string | null | undefined): PendingEdit[] {
  if (!text) return [];
  let raw: unknown;
  try {
    raw = JSON.parse(text);
  } catch {
    return [];
  }
  if (!Array.isArray(raw)) return [];
  const out: PendingEdit[] = [];
  const seen = new Set<string>();
  for (const e of raw as unknown[]) {
    if (typeof e !== 'object' || e === null) continue;
    const o = e as Record<string, unknown>;
    if (
      typeof o['id'] !== 'string' ||
      !Number.isInteger(o['userId']) ||
      !Number.isInteger(o['assetId']) ||
      typeof o['path'] !== 'string' ||
      typeof o['tool'] !== 'string' ||
      !/^[a-z0-9-]{1,20}$/.test(o['tool']) ||
      seen.has(o['id'])
    ) {
      continue;
    }
    seen.add(o['id']);
    out.push({
      id: o['id'],
      userId: o['userId'] as number,
      assetId: o['assetId'] as number,
      photoName: typeof o['photoName'] === 'string' ? o['photoName'] : '',
      tool: o['tool'],
      toolName: typeof o['toolName'] === 'string' ? o['toolName'] : o['tool'],
      path: o['path'],
      fileName: typeof o['fileName'] === 'string' ? o['fileName'] : '',
      size: typeof o['size'] === 'number' ? o['size'] : 0,
      createdAt: typeof o['createdAt'] === 'string' ? o['createdAt'] : '',
    });
  }
  return out;
}

function read(): PendingEdit[] {
  try {
    return parsePending(localStorage.getItem(PENDING_KEY));
  } catch {
    return [];
  }
}

function write(items: PendingEdit[]): void {
  try {
    localStorage.setItem(PENDING_KEY, JSON.stringify(items));
  } catch {
    // The list is a convenience; the files themselves are in the pending folder.
  }
}

interface PendingState {
  items: PendingEdit[];
  add: (item: PendingEdit) => void;
  remove: (id: string) => void;
  reload: () => void;
}

export const usePending = create<PendingState>((set, get) => ({
  items: read(),
  add: (item) => {
    const items = [...get().items.filter((i) => i.id !== item.id), item];
    write(items);
    set({ items });
  },
  remove: (id) => {
    const items = get().items.filter((i) => i.id !== id);
    write(items);
    set({ items });
  },
  reload: () => set({ items: read() }),
}));

export const pendingFor = (items: PendingEdit[], userId: number | undefined): PendingEdit[] =>
  userId === undefined ? [] : items.filter((i) => i.userId === userId);

let counter = 0;
export function newPendingId(): string {
  counter += 1;
  return `${Date.now().toString(36)}-${counter}`;
}
