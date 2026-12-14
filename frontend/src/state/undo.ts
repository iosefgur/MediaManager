import { create } from 'zustand';

/**
 * Room for a shared undo/redo stack (edits and file operations). It is not connected to the server
 * yet: nothing pushes to it, and the header shows its buttons only once `enabled` is true.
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
