import { useEffect, useRef, useState, type FormEvent } from 'react';

import { t } from '../i18n/strings';
import { applyTheme, loadPrefs, savePrefs, type Prefs } from '../platform/prefs';
import { useBrowse } from '../state/browse';
import { showMenuAt, type MenuItem } from '../state/contextMenu';
import { useGroupCounts } from '../state/faceGroups';
import { goBack, goForward, useNav } from '../state/nav';
import { folderTrail, useNames } from '../state/names';
import { useSession } from '../state/session';
import { useUi } from '../state/ui';
import { useUndo } from '../state/undo';
import { Admin } from './Admin';
import { ChangePassword } from './ChangePassword';
import { StatusBar } from './StatusBar';

/** Where the person is: search, duplicates, a set, a folder, or everything. */
function Breadcrumb() {
  const search = useBrowse((s) => s.search);
  const mode = useBrowse((s) => s.mode);
  const setId = useBrowse((s) => s.filter.set_id);
  const folderId = useBrowse((s) => s.filter.folder_id);
  const groupId = useBrowse((s) => s.filter.face_cluster_id);
  const groupCount = useGroupCounts((s) => (groupId === undefined ? undefined : s.counts[groupId]));
  const unsetFilter = useBrowse((s) => s.unsetFilter);
  const setSearch = useBrowse((s) => s.setSearch);
  const setMode = useBrowse((s) => s.setMode);
  const closeSet = useBrowse((s) => s.closeSet);
  const folders = useNames((s) => s.folders);
  const sets = useNames((s) => s.sets);

  let text: string;
  let leave: { label: string; run: () => void } | null = null;
  if (search) {
    text = t('searchResultsFor', { query: search });
    leave = { label: t('searchClear'), run: () => setSearch('') };
  } else if (mode === 'similar') {
    text = t('similarTitle');
    leave = { label: t('similarLeave'), run: () => setMode('browse') };
  } else if (mode === 'duplicates') text = t('duplicatesTitle');
  else if (groupId !== undefined) {
    text = groupCount === undefined ? t('groupChipPlain') : t('groupChip', { count: groupCount });
    leave = { label: t('groupLeave'), run: () => unsetFilter('face_cluster_id') };
  } else if (setId !== undefined) {
    text = sets[setId] ?? t('tabSets');
    leave = { label: t('leaveSet'), run: closeSet };
  } else if (folderId !== undefined) {
    const trail = folderTrail(folders, folderId);
    text = trail.length > 0 ? trail.join(' › ') : t('tabFolders');
  } else text = t('allPhotos');

  return (
    <div className="crumb" data-testid="breadcrumb">
      <h1 dir="auto" title={text}>
        {text}
      </h1>
      {leave && (
        <button type="button" className="icon-btn" aria-label={leave.label} title={leave.label} onClick={leave.run}>
          ×
        </button>
      )}
    </div>
  );
}

export function Header() {
  const user = useSession((s) => s.user);
  const signOut = useSession((s) => s.signOut);
  const setSearch = useBrowse((s) => s.setSearch);
  const active = useBrowse((s) => s.search);
  const [text, setText] = useState(active);
  const searchBox = useRef<HTMLInputElement>(null);
  // The text box follows the search when the history goes back to another one.
  useEffect(() => setText(active), [active]);
  const canBack = useNav((s) => s.canBack);
  const canForward = useNav((s) => s.canForward);
  const undoEnabled = useUndo((s) => s.enabled);
  const canUndo = useUndo((s) => s.undoStack.length > 0);
  const canRedo = useUndo((s) => s.redoStack.length > 0);
  const sidebarOpen = useUi((s) => s.sidebarOpen);
  const toggleSidebar = useUi((s) => s.toggleSidebar);
  const [dialog, setDialog] = useState<'password' | 'admin' | null>(null);

  // `/` and Ctrl+F jump to the search box.
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      const el = e.target as HTMLElement | null;
      if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable)) return;
      if (e.defaultPrevented || e.altKey || e.metaKey) return;
      if ((e.key === '/' && !e.ctrlKey) || ((e.key === 'f' || e.key === 'F') && e.ctrlKey)) {
        if (document.querySelector('[data-testid="viewer"]')) return;
        e.preventDefault();
        searchBox.current?.focus();
        searchBox.current?.select();
      }
    }
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, []);

  function submit(e: FormEvent) {
    e.preventDefault();
    setSearch(text.trim());
  }

  function viewMenu(): MenuItem[] {
    const prefs = loadPrefs();
    const setTheme = (theme: Prefs['theme']) => {
      savePrefs({ theme });
      applyTheme(theme);
    };
    const ui = useUi.getState();
    return [
      { id: 'view-sidebar', label: t('showSidebar'), hint: 'Ctrl+B', checked: ui.sidebarOpen, onSelect: ui.toggleSidebar },
      { id: 'view-sep1', separator: true },
      { id: 'view-justified', label: t('layoutJustified'), checked: ui.layout === 'justified', onSelect: () => ui.setLayout('justified') },
      { id: 'view-square', label: t('layoutSquare'), checked: ui.layout === 'square', onSelect: () => ui.setLayout('square') },
      { id: 'view-filmstrip', label: t('filmstrip'), hint: 'B', checked: ui.filmstrip, onSelect: ui.toggleFilmstrip },
      { id: 'view-sep2', separator: true },
      {
        id: 'view-theme',
        label: t('theme'),
        submenu: [
          { id: 'theme-dark', label: t('themeDark'), checked: prefs.theme === 'dark', onSelect: () => setTheme('dark') },
          { id: 'theme-light', label: t('themeLight'), checked: prefs.theme === 'light', onSelect: () => setTheme('light') },
          { id: 'theme-auto', label: t('themeAuto'), checked: prefs.theme === 'auto', onSelect: () => setTheme('auto') },
        ],
      },
      { id: 'view-fullscreen', label: t('fullscreen'), hint: 'F11', checked: ui.fullscreen, onSelect: () => void ui.toggleFullscreen() },
      { id: 'view-sep3', separator: true },
      { id: 'view-keys', label: t('keyboardShortcuts'), hint: '?', onSelect: () => ui.setShortcuts(true) },
    ];
  }

  function accountMenu(): MenuItem[] {
    return [
      ...(user?.role === 'admin' ? [{ id: 'acct-settings', label: t('settingsEditors'), onSelect: () => useUi.getState().openSettings('editors') }] : []),
      { id: 'acct-pending', label: t('settingsPending'), onSelect: () => useUi.getState().openSettings('pending') },
      { id: 'acct-sep1', separator: true },
      ...(user?.role === 'admin' ? [{ id: 'acct-admin', label: t('admin'), onSelect: () => setDialog('admin' as const) }] : []),
      { id: 'acct-password', label: t('changePassword'), onSelect: () => setDialog('password') },
      { id: 'acct-sep2', separator: true },
      { id: 'acct-signout', label: t('signOut'), onSelect: () => void signOut() },
    ];
  }

  return (
    <header className="topbar">
      <button
        type="button"
        className="bar-btn"
        data-testid="sidebar-toggle"
        aria-label={t('toggleSidebar')}
        aria-expanded={sidebarOpen}
        aria-keyshortcuts="Control+B F9"
        title={`${t('toggleSidebar')} (Ctrl+B)`}
        onClick={toggleSidebar}
      >
        ☰
      </button>
      <div className="history-controls" role="group" aria-label={t('historyLabel')}>
        <button type="button" className="bar-btn" data-testid="nav-back" aria-label={t('back')} title={`${t('back')} (Alt+←)`} disabled={!canBack} onClick={goBack}>
          ←
        </button>
        <button type="button" className="bar-btn" data-testid="nav-forward" aria-label={t('forward')} title={`${t('forward')} (Alt+→)`} disabled={!canForward} onClick={goForward}>
          →
        </button>
        {undoEnabled && (
          <>
            <button type="button" className="bar-btn text" data-testid="undo" disabled={!canUndo} onClick={() => void useUndo.getState().undo()}>
              {t('undo')}
            </button>
            <button type="button" className="bar-btn text" data-testid="redo" disabled={!canRedo} onClick={() => void useUndo.getState().redo()}>
              {t('redo')}
            </button>
          </>
        )}
      </div>
      <Breadcrumb />
      <form role="search" className="search" onSubmit={submit}>
        <input
          ref={searchBox}
          type="search"
          aria-label={t('search')}
          placeholder={t('searchPlaceholder')}
          value={text}
          onChange={(e) => setText(e.target.value)}
          dir="auto"
          maxLength={300}
        />
        <button type="submit" className="bar-btn" aria-label={t('search')} title={t('search')}>
          ⌕
        </button>
      </form>
      <span className="spacer" />
      <StatusBar />
      <button
        type="button"
        className="bar-btn text"
        data-testid="view-options"
        aria-haspopup="menu"
        title={t('viewOptions')}
        onClick={(e) => showMenuAt(e.currentTarget, viewMenu(), 'below')}
      >
        {t('viewOptions')}
      </button>
      <button
        type="button"
        className="bar-btn text who"
        data-testid="account-menu"
        aria-haspopup="menu"
        title={t('account')}
        onClick={(e) => showMenuAt(e.currentTarget, accountMenu(), 'below')}
      >
        <span dir="auto">{user?.display_name}</span>
      </button>
      {dialog === 'password' && <ChangePassword onClose={() => setDialog(null)} />}
      {dialog === 'admin' && <Admin onClose={() => setDialog(null)} />}
    </header>
  );
}
