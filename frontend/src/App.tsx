import { useEffect } from 'react';

import { t } from './i18n/strings';
import { Header } from './components/Header';
import { Library } from './components/Library';
import { SignIn } from './components/SignIn';
import { Sidebar } from './components/Sidebar';
import { ContextMenu } from './components/ContextMenu';
import { EditBanner } from './components/EditBanner';
import { Settings } from './components/Settings';
import { ShortcutsDialog } from './components/ShortcutsDialog';
import { Toasts } from './components/Toasts';
import { startEvents, stopEvents } from './state/events';
import { startNavHistory } from './state/nav';
import { useEditors } from './state/editors';
import { useSession } from './state/session';
import { useNarrow, useUi } from './state/ui';

/** True when a key press belongs to a text field. */
function typing(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  return !!el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable);
}

/** Keys that work everywhere: sidebar, full screen, the shortcut list. */
function useWindowKeys(): void {
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.defaultPrevented) return;
      const ui = useUi.getState();
      if (e.key === 'F11' && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        void ui.toggleFullscreen();
        return;
      }
      if (typing(e.target) || e.altKey || e.metaKey) return;
      const inViewer = !!document.querySelector('[data-testid="viewer"], .slideshow');
      if (!inViewer && (e.key === 'F9' || ((e.key === 'b' || e.key === 'B') && e.ctrlKey))) {
        e.preventDefault();
        ui.toggleSidebar();
      } else if (e.key === '?' && !e.ctrlKey) {
        e.preventDefault();
        ui.setShortcuts(true);
      }
    }
    // The web view would open its own menu or reload on some of these.
    const onMenu = (e: MouseEvent) => {
      if (!typing(e.target)) e.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    window.addEventListener('contextmenu', onMenu);
    const onFs = () => useUi.setState({ fullscreen: !!document.fullscreenElement || useUi.getState().fullscreen });
    document.addEventListener('fullscreenchange', onFs);
    return () => {
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('contextmenu', onMenu);
      document.removeEventListener('fullscreenchange', onFs);
    };
  }, []);
}

export function App() {
  const phase = useSession((s) => s.phase);
  const restore = useSession((s) => s.restore);
  const sidebarOpen = useUi((s) => s.sidebarOpen);
  const closeSidebar = useUi((s) => s.setSidebar);
  const narrow = useNarrow();
  useWindowKeys();

  useEffect(() => {
    void restore();
  }, [restore]);

  useEffect(() => {
    if (phase !== 'signed_in') return;
    startEvents();
    void useEditors.getState().load();
    const stopHistory = startNavHistory();
    return () => {
      stopEvents();
      stopHistory();
    };
  }, [phase]);

  if (phase === 'starting') return <p className="starting" role="status">{t('loading')}</p>;
  if (phase === 'signed_out') return <><SignIn /><Toasts /></>;

  return (
    <div className="app">
      <a className="skip" href="#main">
        {t('skipToContent')}
      </a>
      <Header />
      <div className={`body${sidebarOpen && !narrow ? ' with-sidebar' : ''}`}>
        {sidebarOpen && !narrow && <Sidebar />}
        {sidebarOpen && narrow && (
          <>
            {/* Clicking outside the overlay closes it; Esc and the toggle button do the same for the keyboard. */}
            <div className="scrim" role="presentation" onMouseDown={() => closeSidebar(false)} />
            <Sidebar overlay onClose={() => closeSidebar(false)} />
          </>
        )}
        <main id="main" tabIndex={-1}>
          <Library />
        </main>
      </div>
      <EditBanner />
      <Settings />
      <ShortcutsDialog />
      <ContextMenu />
      <Toasts />
    </div>
  );
}
