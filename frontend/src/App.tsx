import { useEffect, useState } from 'react';

import { t } from './i18n/strings';
import { Header } from './components/Header';
import { Library } from './components/Library';
import { SignIn } from './components/SignIn';
import { Sidebar } from './components/Sidebar';
import { ContextMenu } from './components/ContextMenu';
import { EditBanner } from './components/EditBanner';
import { ScanNotice } from './components/ScanNotice';
import { Settings } from './components/Settings';
import { ShortcutsDialog } from './components/ShortcutsDialog';
import { ThemesDialog } from './components/ThemesDialog';
import { Toasts } from './components/Toasts';
import { startEvents, stopEvents } from './state/events';
import { startNavHistory } from './state/nav';
import { scanSeenKey } from './platform/scanSeen';
import { startScanReports, stopScanReports } from './state/scanReport';
import { useEditors } from './state/editors';
import { useSession } from './state/session';
import { useNarrow, useUi } from './state/ui';

/** True when a key press belongs to a text field. */
function typing(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  return !!el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable);
}

/** Keys that work everywhere: sidebar, full screen, the shortcut list. */
export function useWindowKeys(): void {
  useEffect(() => {
    function onKey(e: KeyboardEvent) {
      if (e.defaultPrevented) return;
      const ui = useUi.getState();
      if (e.key === 'F11' && !e.ctrlKey && !e.altKey) {
        e.preventDefault();
        void ui.toggleFullscreen();
        return;
      }
      const inViewer = !!document.querySelector('[data-testid="viewer"], .slideshow');
      // Dialogs, menus and popovers stop Esc themselves; the viewer and slideshow handle their own.
      if (e.key === 'Escape' && !inViewer && ui.fullscreen && !e.ctrlKey && !e.altKey && !e.metaKey) {
        e.preventDefault();
        void ui.toggleFullscreen();
        return;
      }
      if (typing(e.target) || e.altKey || e.metaKey) return;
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

/** Small way out of full screen that fades when the mouse rests; hidden by CSS while the viewer has its own button. */
export function FullscreenExit() {
  const fullscreen = useUi((s) => s.fullscreen);
  const [awake, setAwake] = useState(true);
  useEffect(() => {
    if (!fullscreen) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const wake = () => {
      setAwake(true);
      clearTimeout(timer);
      timer = setTimeout(() => setAwake(false), 2500);
    };
    wake();
    window.addEventListener('mousemove', wake);
    return () => {
      clearTimeout(timer);
      window.removeEventListener('mousemove', wake);
    };
  }, [fullscreen]);
  if (!fullscreen) return null;
  const label = t('exitFullscreen');
  return (
    <button
      type="button"
      className={`fs-exit${awake ? '' : ' idle'}`}
      data-testid="fullscreen-exit"
      aria-label={label}
      aria-keyshortcuts="F11 Escape"
      title={t('exitFullscreenHint')}
      onClick={() => void useUi.getState().toggleFullscreen()}
    >
      ⤡
    </button>
  );
}

export function App() {
  const phase = useSession((s) => s.phase);
  const userId = useSession((s) => s.user?.id);
  const server = useSession((s) => s.server);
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

  useEffect(() => {
    if (phase !== 'signed_in' || userId === undefined) return;
    startScanReports(scanSeenKey(server, userId));
    return stopScanReports;
  }, [phase, userId, server]);

  if (phase === 'starting') return <p className="starting" role="status">{t('loading')}</p>;
  if (phase === 'signed_out') return <><SignIn /><Toasts /></>;

  return (
    <div className="app">
      <a className="skip" href="#main">
        {t('skipToContent')}
      </a>
      <Header />
      <div className="content">
      <ScanNotice />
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
      </div>
      <EditBanner />
      <Settings />
      <ShortcutsDialog />
      <ThemesDialog />
      <ContextMenu />
      <FullscreenExit />
      <Toasts />
    </div>
  );
}
