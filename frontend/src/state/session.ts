import { create } from 'zustand';

import { api, call, setToken, setUnauthenticatedHandler } from '../api/client';
import { ApiError } from '../api/errors';
import type { User } from '../api/types';
import { configureServer } from '../api/transport';
import { clearToken, loadToken, saveToken } from '../platform/secrets';
import { loadPrefs, savePrefs } from '../platform/prefs';
import { resetBrowse } from './browse';
import { resetFolders } from './folders';
import { resetSources } from './sources';
import { setAuthLostHandler, stopEvents } from './events';

interface SessionState {
  phase: 'starting' | 'signed_out' | 'signed_in';
  user: User | null;
  server: string;
  notice: string | null;
  restore: () => Promise<void>;
  signIn: (server: string, username: string, password: string) => Promise<void>;
  signOut: () => Promise<void>;
  changePassword: (current: string, next: string) => Promise<void>;
}

export const useSession = create<SessionState>((set) => ({
  phase: 'starting',
  user: null,
  server: loadPrefs().server,
  notice: null,

  /** On start: use the stored token if the server still accepts it. */
  async restore() {
    const prefs = loadPrefs();
    try {
      if (!prefs.server) throw new Error('no server');
      await configureServer(prefs.server);
      const token = await loadToken();
      if (!token) throw new Error('no token');
      setToken(token);
      const user = await call(api.GET('/me'));
      set({ phase: 'signed_in', user, server: prefs.server });
    } catch (error) {
      if (error instanceof ApiError && error.code === 'network') {
        // Keep the token; the server may only be off for now.
        setToken(null);
      } else {
        setToken(null);
        if (error instanceof ApiError && error.status === 401) await clearToken().catch(() => undefined);
      }
      set({ phase: 'signed_out', user: null });
    }
  },

  async signIn(server, username, password) {
    const origin = await configureServer(server);
    setToken(null);
    const result = await call(
      api.POST('/auth/login', { body: { username, password, client_name: 'Desktop app' } }),
    );
    setToken(result.token);
    await saveToken(result.token);
    savePrefs({ server: origin, username });
    set({ phase: 'signed_in', user: result.user, server: origin, notice: null });
  },

  async signOut() {
    stopEvents();
    try {
      await call(api.POST('/auth/logout'));
    } catch {
      // The session may already be gone; local sign-out must still work.
    }
    setToken(null);
    await clearToken().catch(() => undefined);
    resetFolders();
    resetSources();
    resetBrowse();
    set({ phase: 'signed_out', user: null, notice: null });
  },

  async changePassword(current, next) {
    await call(api.PUT('/me/password', { body: { current_password: current, new_password: next } }));
  },
}));

function handleUnauthenticated(): void {
  if (useSession.getState().phase !== 'signed_in') return;
  stopEvents();
  setToken(null);
  void clearToken().catch(() => undefined);
  resetFolders();
  resetSources();
  resetBrowse();
  useSession.setState({ phase: 'signed_out', user: null, notice: 'err_unauthenticated' });
}
setUnauthenticatedHandler(handleUnauthenticated);
setAuthLostHandler(handleUnauthenticated);
