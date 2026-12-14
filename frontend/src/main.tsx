import { StrictMode, type ReactNode } from 'react';
import { createRoot } from 'react-dom/client';

import { applyTheme, loadPrefs } from './platform/prefs';
import { launchMode } from './platform/screensaver';
import { installZoomGuards } from './platform/zoomGuard';
import './styles.css';

installZoomGuards();
applyTheme(loadPrefs().theme);

/** The same program is the app and, with the arguments Windows gives a screensaver, the screensaver. */
async function start() {
  const mode = await launchMode();
  let screen: ReactNode;
  if (mode === 'saver') {
    const { SaverApp } = await import('./saver/SaverApp');
    screen = <SaverApp />;
  } else if (mode === 'config') {
    const { SaverConfig } = await import('./saver/SaverConfig');
    screen = <SaverConfig />;
  } else if (mode === 'preview') {
    screen = null;
  } else {
    const { App } = await import('./App');
    screen = <App />;
  }
  createRoot(document.getElementById('root')!).render(<StrictMode>{screen}</StrictMode>);
}
void start();
