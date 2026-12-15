import { useState, type FormEvent } from 'react';

import { api, call } from '../api/client';
import { errorMessage } from '../api/errors';
import type { AssetFilter, SavedView } from '../api/types';
import { useRemote } from '../data/useRemote';
import { t } from '../i18n/strings';
import { normalizeFilter } from '../lib/filter';
import { useBrowse } from '../state/browse';
import { useSession } from '../state/session';
import { toastError } from '../state/toast';
import { Dialog } from './Dialog';

export function SavedViews() {
  const me = useSession((s) => s.user);
  const applyView = useBrowse((s) => s.applyView);
  const views = useRemote(async () => (await call(api.GET('/saved-views'))).items, []);
  const [saving, setSaving] = useState(false);
  const groupShown = useBrowse((s) => s.filter.face_cluster_id !== undefined);

  async function remove(v: Pick<SavedView, "id" | "revision">) {
    try {
      await call(api.DELETE('/saved-views/{id}', { params: { path: { id: v.id }, query: { revision: v.revision } } }));
    } catch (e) {
      toastError(errorMessage(e));
    }
    views.reload();
  }

  return (
    <div className="views-panel">
      <button type="button" disabled={groupShown} aria-describedby={groupShown ? 'save-view-group-help' : undefined} onClick={() => setSaving(true)}>
        {t('saveView')}
      </button>
      {groupShown && (
        <p id="save-view-group-help" className="hint" data-testid="save-view-group-help">
          {t('saveViewNotForGroup')}
        </p>
      )}
      {views.data?.length === 0 && <p className="hint">{t('noViews')}</p>}
      <ul className="plain">
        {views.data?.map((v) => (
          <li key={v.id} className="set-row">
            <button type="button" className="set-open" onClick={() => applyView(v.filter as AssetFilter, v.sort)}>
              <span dir="auto" className="name">
                {v.name}
              </span>
              <span className="sub">{v.visibility === 'shared' ? t('shared') : t('private')}</span>
            </button>
            {(v.owner_id === me?.id || (me?.role === 'admin' && v.visibility === 'shared')) && (
              <button type="button" className="link danger" aria-label={t('deleteView', { name: v.name })} onClick={() => void remove(v)}>
                {t('delete')}
              </button>
            )}
          </li>
        ))}
      </ul>
      {saving && <SaveView onClose={() => setSaving(false)} onSaved={views.reload} />}
    </div>
  );
}

function SaveView({ onClose, onSaved }: { onClose: () => void; onSaved: () => void }) {
  const filter = useBrowse((s) => s.filter);
  const sort = useBrowse((s) => s.sort);
  const [name, setName] = useState('');
  const [visibility, setVisibility] = useState<'private' | 'shared'>('private');
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    // A set's own order cannot be saved in a view, and a view of a set is the set itself.
    const body = { name, visibility, filter: normalizeFilter(filter), sort: sort === 'set_order' ? ('taken_desc' as const) : sort };
    try {
      await call(api.POST('/saved-views', { body }));
      onSaved();
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <Dialog title={t('saveView')} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <label>
          {t('viewName')}
          <input value={name} onChange={(e) => setName(e.target.value)} dir="auto" required maxLength={200} />
        </label>
        <label>
          {t('visibility')}
          <select data-testid="view-visibility" aria-describedby="view-visibility-help" value={visibility} onChange={(e) => setVisibility(e.target.value as 'private' | 'shared')}>
            <option value="private">{t('private')}</option>
            <option value="shared">{t('shared')}</option>
          </select>
        </label>
        <ul id="view-visibility-help" className="hint help-list" data-testid="view-visibility-help">
          <li className={visibility === 'private' ? 'now' : ''}>{t('visibilityPrivateHelp')}</li>
          <li className={visibility === 'shared' ? 'now' : ''}>{t('visibilitySharedViewHelp')}</li>
        </ul>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="row end">
          <button type="button" onClick={onClose}>
            {t('cancel')}
          </button>
          <button type="submit" className="primary">
            {t('save')}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
