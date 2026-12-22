import { call, api, setToken } from '../api/client';
import { ApiError } from '../api/errors';
import { configureServer } from '../api/transport';
import { fetchAll } from '../data/queries';
import type { AssetSummary } from '../api/types';
import { loadToken } from '../platform/secrets';

export type ConnectResult = 'ok' | 'no_server' | 'no_token' | 'unreachable' | 'unauthorized';

/**
 * Use the stored session for the screensaver. It never signs in, never asks for a password and
 * never deletes the stored token: a wrong or old token only means "show the clock".
 */
export async function connectForSaver(server: string): Promise<ConnectResult> {
  if (!server) return 'no_server';
  try {
    await configureServer(server);
  } catch {
    return 'no_server';
  }
  let token: string | null = null;
  try {
    token = await loadToken();
  } catch {
    return 'no_token';
  }
  if (!token) return 'no_token';
  setToken(token);
  try {
    await call(api.GET('/me'));
    return 'ok';
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) return 'unauthorized';
    return 'unreachable';
  }
}

export async function loadSetPhotos(setId: number, cap = 3000): Promise<AssetSummary[]> {
  return fetchAll({ set_id: setId, versions: 'latest', media_kind: 'image' }, 'set_order', cap);
}
