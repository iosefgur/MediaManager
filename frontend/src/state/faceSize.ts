import { create } from 'zustand';

import { clampSize, LIST_FACE, PAGE_FACE } from '../lib/faceSize';
import { loadPrefs, savePrefs } from '../platform/prefs';

interface FaceSizeState {
  list: number;
  page: number;
  setList: (size: number) => void;
  setPage: (size: number) => void;
}

/** Face crop sizes of the People panel, kept in the preferences like the photo thumbnail size. */
export const useFaceSize = create<FaceSizeState>((set) => {
  const p = loadPrefs();
  return {
    list: p.listFace,
    page: p.pageFace,
    setList: (size) => {
      const next = clampSize(LIST_FACE, size);
      set({ list: next });
      savePrefs({ listFace: next });
    },
    setPage: (size) => {
      const next = clampSize(PAGE_FACE, size);
      set({ page: next });
      savePrefs({ pageFace: next });
    },
  };
});
