import { api, call } from '../api/client';
import { t } from '../i18n/strings';
import { pushServerChange } from '../state/undo';

export type VideoPeopleAction = 'confirm' | 'remove';

/** Undo of a server change by its change_id. */
export async function undoServerChange(id: number): Promise<void> {
  await call(api.POST('/changes/{id}/undo', { params: { path: { id } } }));
}

/**
 * Says yes ("confirm", also to add a person by hand) or no ("remove") to people in videos, and puts the
 * change on the undo stack. Nothing is pushed when nothing changed (no change_id).
 */
export async function setVideoPeople(assetIds: number[], personIds: number[], action: VideoPeopleAction): Promise<{ changed: number }> {
  const send = () => call(api.POST('/assets/bulk-video-people', { body: { asset_ids: assetIds, person_ids: personIds, action } }));
  const out = await send();
  if (typeof out.change_id === 'number') {
    pushServerChange(
      t('undoVideoPeople'),
      out.change_id,
      async () => (await send()).change_id,
      undoServerChange,
    );
  }
  return { changed: out.changed };
}

/**
 * "Not this place": says the place borrowed from nearby photos is wrong. The server rejects the
 * `same_folder_photos` claim and returns a change_id, which goes on the undo stack. Nothing is
 * pushed when nothing changed.
 */
export async function rejectNearbyPlace(assetId: number): Promise<void> {
  const send = () => call(api.POST('/assets/bulk-location', { body: { selection: { asset_ids: [assetId] }, location: { type: 'unknown' } } }));
  const out = await send();
  if (typeof out.change_id === 'number') {
    pushServerChange(t('undoPlaceRejected'), out.change_id, async () => (await send()).change_id, undoServerChange);
  }
}
