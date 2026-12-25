import { api, call } from '../api/client';
import { errorMessage } from '../api/errors';
import { t } from '../i18n/strings';
import { isStreamPath } from '../lib/video';
import { startPlayer } from '../platform/player';
import { playbackSrc } from '../platform/stream';
import { toast, toastError } from './toast';
import { useUi } from './ui';

const playing = new Set<number>();

/**
 * Ask the server for a link to the video and open it in the player. A missing or unusable player
 * opens the setting. The link is never logged or shown.
 */
export async function playVideo(assetId: number): Promise<boolean> {
  if (playing.has(assetId)) return false;
  playing.add(assetId);
  try {
    const link = await call(api.POST('/assets/{id}/stream-link', { params: { path: { id: assetId } } }));
    if (!isStreamPath(link.url_path)) {
      toastError(t('err_unknown'));
      return false;
    }
    const result = await startPlayer(link.url_path);
    if (result === 'started') return true;
    if (result === 'no_player' || result === 'player_missing') {
      toast(t(result === 'no_player' ? 'videoNoPlayerSet' : 'videoPlayerMissing'));
      useUi.getState().openSettings('player');
    } else toastError(t('err_unknown'));
    return false;
  } catch (e) {
    toastError(errorMessage(e));
    return false;
  } finally {
    playing.delete(assetId);
  }
}

/**
 * A fresh link to the playback copy, as the address the `<video>` reads. Throws `ApiError` (404
 * `playback_not_ready` while the copy is pending or failed). The link is never logged or shown.
 */
export async function playbackLink(assetId: number): Promise<string> {
  const link = await call(api.POST('/assets/{id}/stream-link', { params: { path: { id: assetId } }, body: { kind: 'playback' } }));
  const src = playbackSrc(link.url_path);
  if (!src) throw new Error('bad link');
  return src;
}
