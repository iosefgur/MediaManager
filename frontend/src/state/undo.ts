import { create } from 'zustand';

/**
 * The shared undo/redo stack. The header shows its buttons once `enabled` is true, which the first
 * server change (`pushServerChange`) does.
 */
export interface UndoEntry {
  label: string;
  undo: () => Promise<void>;
  redo: () => Promise<void>;
}

interface UndoState {
  enabled: boolean;
  undoStack: UndoEntry[];
  redoStack: UndoEntry[];
  push: (entry: UndoEntry) => void;
  undo: () => Promise<void>;
  redo: () => Promise<void>;
}

export const useUndo = create<UndoState>((set, get) => ({
  enabled: false,
  undoStack: [],
  redoStack: [],
  push: (entry) => set((s) => ({ undoStack: [...s.undoStack, entry], redoStack: [] })),
  async undo() {
    const entry = get().undoStack.at(-1);
    if (!entry) return;
    await entry.undo();
    set((s) => ({ undoStack: s.undoStack.slice(0, -1), redoStack: [...s.redoStack, entry] }));
  },
  async redo() {
    const entry = get().redoStack.at(-1);
    if (!entry) return;
    await entry.redo();
    set((s) => ({ redoStack: s.redoStack.slice(0, -1), undoStack: [...s.undoStack, entry] }));
  },
}));

/**
 * Puts an edit the server can undo (`undoChange` with the `change_id`) on the stack. Undo sends the
 * change_id; redo sends the original request again, which returns a new change_id for the next undo.
 */
export function pushServerChange(label: string, changeId: number, resend: () => Promise<number | null | undefined>, run: (id: number) => Promise<void>): void {
  let id = changeId;
  useUndo.setState({ enabled: true });
  useUndo.getState().push({
    label,
    undo: () => run(id),
    async redo() {
      const next = await resend();
      if (typeof next === 'number') id = next;
    },
  });
}
