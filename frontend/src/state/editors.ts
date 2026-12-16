import { create } from 'zustand';

import { errorMessage } from '../api/errors';
import type { EditorList, LaunchStyle } from '../lib/editors';
import { addEditor, editingAvailable, detectEditors, listEditors, removeEditor, setDefaultEditor } from '../platform/editors';
import { toastError } from './toast';

const DETECTED_KEY = 'mm.editors.detected';

interface EditorsState {
  list: EditorList;
  loaded: boolean;
  busy: boolean;
  load: () => Promise<void>;
  detect: () => Promise<void>;
  add: (id: string, name: string, path: string, launch: LaunchStyle) => Promise<boolean>;
  remove: (id: string) => Promise<void>;
  setDefault: (id: string | null) => Promise<void>;
}

const fail = (e: unknown) => toastError(typeof e === 'string' ? e : errorMessage(e));

export const useEditors = create<EditorsState>((set, get) => ({
  list: { editors: [], default: null },
  loaded: false,
  busy: false,
  load: async () => {
    try {
      const list = await listEditors();
      set({ list, loaded: true });
      // The first time, look for the usual programs without being asked.
      let first = false;
      try {
        first = localStorage.getItem(DETECTED_KEY) === null;
      } catch {
        // Fine: then it looks each time.
      }
      // Only the desktop app has editors to look for; in a browser this would only raise an error toast.
      if (first && list.editors.length === 0 && editingAvailable()) await get().detect();
    } catch {
      set({ loaded: true });
    }
  },
  detect: async () => {
    set({ busy: true });
    try {
      set({ list: await detectEditors() });
      try {
        localStorage.setItem(DETECTED_KEY, '1');
      } catch {
        // Ignore.
      }
    } catch (e) {
      fail(e);
    } finally {
      set({ busy: false });
    }
  },
  add: async (id, name, path, launch) => {
    try {
      set({ list: await addEditor(id, name, path, launch) });
      return true;
    } catch (e) {
      fail(e);
      return false;
    }
  },
  remove: async (id) => {
    try {
      set({ list: await removeEditor(id) });
    } catch (e) {
      fail(e);
    }
  },
  setDefault: async (id) => {
    try {
      set({ list: await setDefaultEditor(id) });
    } catch (e) {
      fail(e);
    }
  },
}));
