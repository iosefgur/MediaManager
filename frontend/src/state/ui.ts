import { useEffect, useState } from 'react';
import { create } from 'zustand';

import { loadPrefs, savePrefs, type Prefs } from '../platform/prefs';
import { setFullscreen } from '../platform/windowing';

export type SettingsTab = 'editors' | 'sources' | 'pending' | 'player';
export type SidebarTab = 'folders' | 'timeline' | 'sets' | 'people' | 'views';

/** Window-level view state: what is shown around the photos. The parts people choose are remembered. */
interface UiState {
  sidebarOpen: boolean;
  layout: Prefs['layout'];
  filmstrip: boolean;
  peopleSort: Prefs['peopleSort'];
  fullscreen: boolean;
  filtersOpen: boolean;
  shortcutsOpen: boolean;
  themesOpen: boolean;
  settings: SettingsTab | null;
  /** The sidebar tab that is shown. */
  sidebarTab: SidebarTab;
  /** Counts up with every request to focus the current folder in the tree (the G key). */
  folderFocusRequest: number;
  /** Place in the top bar where the library puts its own controls. */
  barSlot: HTMLElement | null;
  /** Where the photo being opened was on screen, for the zoom-in transition. */
  openFrom: { x: number; y: number; w: number; h: number } | null;
  toggleSidebar: () => void;
  setSidebar: (open: boolean) => void;
  setLayout: (layout: Prefs['layout']) => void;
  setPeopleSort: (sort: Prefs['peopleSort']) => void;
  toggleFilmstrip: () => void;
  toggleFullscreen: () => Promise<void>;
  setFilters: (open: boolean) => void;
  setShortcuts: (open: boolean) => void;
  setThemes: (open: boolean) => void;
  openSettings: (tab: SettingsTab | null) => void;
  setSidebarTab: (tab: SidebarTab) => void;
  requestFolderFocus: () => void;
  setBarSlot: (el: HTMLElement | null) => void;
  setOpenFrom: (rect: UiState['openFrom']) => void;
}

const prefs = loadPrefs();

export const useUi = create<UiState>((set, get) => ({
  sidebarOpen: prefs.sidebarOpen,
  layout: prefs.layout,
  filmstrip: prefs.filmstrip,
  peopleSort: prefs.peopleSort,
  fullscreen: false,
  filtersOpen: false,
  shortcutsOpen: false,
  themesOpen: false,
  settings: null,
  sidebarTab: 'folders',
  folderFocusRequest: 0,
  barSlot: null,
  openFrom: null,
  toggleSidebar: () => get().setSidebar(!get().sidebarOpen),
  setSidebar: (sidebarOpen) => {
    savePrefs({ sidebarOpen });
    set({ sidebarOpen });
  },
  setLayout: (layout) => {
    savePrefs({ layout });
    set({ layout });
  },
  setPeopleSort: (peopleSort) => {
    savePrefs({ peopleSort });
    set({ peopleSort });
  },
  toggleFilmstrip: () => {
    const filmstrip = !get().filmstrip;
    savePrefs({ filmstrip });
    set({ filmstrip });
  },
  toggleFullscreen: async () => {
    const want = !get().fullscreen;
    set({ fullscreen: await setFullscreen(want) });
  },
  setFilters: (filtersOpen) => set({ filtersOpen }),
  setShortcuts: (shortcutsOpen) => set({ shortcutsOpen }),
  setThemes: (themesOpen) => set({ themesOpen }),
  openSettings: (settings) => set({ settings }),
  setSidebarTab: (sidebarTab) => set({ sidebarTab }),
  requestFolderFocus: () => set((s) => ({ folderFocusRequest: s.folderFocusRequest + 1 })),
  setBarSlot: (barSlot) => set({ barSlot }),
  setOpenFrom: (openFrom) => set({ openFrom }),
}));

/** The sidebar becomes an overlay below this window width. */
export const NARROW_PX = 900;

export function useNarrow(limit = NARROW_PX): boolean {
  const query = `(max-width: ${limit - 1}px)`;
  const [narrow, setNarrow] = useState(() => typeof window !== 'undefined' && !!window.matchMedia && window.matchMedia(query).matches);
  useEffect(() => {
    if (!window.matchMedia) return;
    const mq = window.matchMedia(query);
    const on = () => setNarrow(mq.matches);
    on();
    mq.addEventListener('change', on);
    return () => mq.removeEventListener('change', on);
  }, [query]);
  return narrow;
}

export function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined' && !!window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}
