import type { MouseEvent as ReactMouseEvent } from 'react';
import { create } from 'zustand';

export interface MenuItem {
  id: string;
  label?: string;
  /** Shortcut shown on the right, as text. */
  hint?: string;
  disabled?: boolean;
  /** Shows a check mark (and is announced as checked). */
  checked?: boolean;
  danger?: boolean;
  /** Small colour squares before the label (a theme's colours); decoration only, the label says what it is. */
  swatch?: readonly string[];
  separator?: boolean;
  onSelect?: () => void;
  submenu?: MenuItem[];
}

interface MenuState {
  at: { x: number; y: number } | null;
  items: MenuItem[];
  /** Where focus goes back to when the menu closes. */
  returnTo: HTMLElement | null;
  open: (at: { x: number; y: number }, items: MenuItem[]) => void;
  close: () => void;
}

export const useContextMenu = create<MenuState>((set) => ({
  at: null,
  items: [],
  returnTo: null,
  open: (at, items) => set({ at, items: tidy(items), returnTo: document.activeElement as HTMLElement | null }),
  close: () => set({ at: null, items: [] }),
}));

/** No leading, trailing or doubled separators, and no empty submenus. */
export function tidy(items: MenuItem[]): MenuItem[] {
  const out: MenuItem[] = [];
  for (const item of items) {
    if (item.submenu) {
      const sub = tidy(item.submenu);
      if (sub.length === 0) continue;
      out.push({ ...item, submenu: sub });
      continue;
    }
    if (item.separator && (out.length === 0 || out[out.length - 1]!.separator)) continue;
    out.push(item);
  }
  while (out.length > 0 && out[out.length - 1]!.separator) out.pop();
  return out;
}

/** Right-click: show `items` at the pointer and keep the web view's own menu away. */
export function showMenu(e: ReactMouseEvent | MouseEvent, items: MenuItem[]): void {
  e.preventDefault();
  e.stopPropagation();
  useContextMenu.getState().open({ x: e.clientX, y: e.clientY }, items);
}

/** The Menu key, Shift+F10 or a menu button: show the menu on an element, or just below it. */
export function showMenuAt(el: Element, items: MenuItem[], place: 'inside' | 'below' = 'inside'): void {
  const r = el.getBoundingClientRect();
  const at = place === 'below' ? { x: r.left, y: r.bottom + 2 } : { x: r.left + Math.min(r.width / 2, 40), y: r.top + Math.min(r.height / 2, 40) };
  useContextMenu.getState().open(at, items);
}

export const closeMenu = (): void => useContextMenu.getState().close();

/** The Menu key or Shift+F10 on an element: show its menu below it. Returns true when it did. */
export function menuKey(e: { key: string; shiftKey: boolean; currentTarget: Element; preventDefault: () => void }, items: MenuItem[]): boolean {
  if (e.key !== 'ContextMenu' && !(e.key === 'F10' && e.shiftKey)) return false;
  e.preventDefault();
  showMenuAt(e.currentTarget, items);
  return true;
}
