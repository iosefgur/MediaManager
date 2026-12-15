import { useEffect } from 'react';

import { useBrowse } from './browse';
import { stepFolder } from './folders';
import { useUi } from './ui';

/** True when a key press belongs to a text field. */
function typing(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  return !!el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable);
}

/** A dialog, menu, viewer or slideshow is open: the keys belong to it. */
function covered(): boolean {
  return !!document.querySelector('[role="dialog"], [role="menu"], [aria-modal="true"], [data-testid="viewer"], .slideshow');
}

/**
 * Alt+Down and Alt+Up choose the next and previous folder in the tree; G goes to the current folder in the tree;
 * Alt+Home shows all photos.
 * Returns true when the key was ours.
 */
export function onFolderKey(e: KeyboardEvent): boolean {
  if (e.defaultPrevented || e.ctrlKey || e.metaKey || typing(e.target) || covered()) return false;
  if (e.altKey && !e.shiftKey && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
    e.preventDefault();
    void stepFolder(e.key === 'ArrowDown' ? 1 : -1);
    return true;
  }
  if (e.altKey && !e.shiftKey && e.key === 'Home') {
    e.preventDefault();
    useBrowse.getState().showAll();
    return true;
  }
  if (!e.altKey && !e.shiftKey && (e.key === 'g' || e.key === 'G')) {
    e.preventDefault();
    const ui = useUi.getState();
    ui.setSidebar(true);
    ui.setSidebarTab('folders');
    ui.requestFolderFocus();
    return true;
  }
  return false;
}

/** Folder keys for the whole library screen. */
export function useFolderKeys(): void {
  useEffect(() => {
    window.addEventListener('keydown', onFolderKey);
    return () => window.removeEventListener('keydown', onFolderKey);
  }, []);
}

