import { useState } from 'react';

import { api, call } from '../api/client';
import { errorMessage } from '../api/errors';
import type { SetInfo, Tag } from '../api/types';
import { useRemote } from '../data/useRemote';
import { t } from '../i18n/strings';
import { chunks } from '../lib/chunks';
import { toast, toastError } from '../state/toast';
import { Dialog } from './Dialog';
import { SetEditor } from './SetsPanel';
import { TagPicker } from './TagPicker';

/** The server takes up to 1,000 photo IDs per request. */
const MAX_IDS = 1000;

export function BulkTagDialog({ ids, onClose, onDone }: { ids: number[]; onClose: () => void; onDone: () => void }) {
  const [add, setAdd] = useState<Tag[]>([]);
  const [remove, setRemove] = useState<Tag[]>([]);
  const [busy, setBusy] = useState(false);

  async function apply() {
    setBusy(true);
    let changed = 0;
    let skipped = 0;
    try {
      for (const part of chunks(ids, MAX_IDS)) {
        const r = await call(
          api.POST('/assets/bulk-tags', {
            body: { selection: { asset_ids: part }, add_tag_ids: add.map((x) => x.id), remove_tag_ids: remove.map((x) => x.id) },
          }),
        );
        changed += r.changed;
        skipped += r.skipped;
      }
      toast(t('bulkTagDone', { changed, skipped }));
      onDone();
      onClose();
    } catch (e) {
      toastError(errorMessage(e));
      setBusy(false);
    }
  }

  const list = (tags: Tag[], set: (v: Tag[]) => void) => (
    <ul className="chips">
      {tags.map((x) => (
        <li key={x.id} className="chip" dir="auto">
          {x.name}
          <button type="button" aria-label={t('removeFilter', { name: x.name })} onClick={() => set(tags.filter((y) => y.id !== x.id))}>
            ×
          </button>
        </li>
      ))}
    </ul>
  );

  return (
    <Dialog title={t('bulkTagTitle', { count: ids.length })} onClose={onClose}>
      <div className="stack">
        <h3>{t('tagsToAdd')}</h3>
        {list(add, setAdd)}
        <TagPicker label={t('tagsToAdd')} allowCreate placeholder={t('addTagPlaceholder')} skipIds={add.map((x) => x.id)} onPick={(x) => setAdd([...add, x])} />
        <h3>{t('tagsToRemove')}</h3>
        <p className="hint">{t('rejectTagHelp')}</p>
        {list(remove, setRemove)}
        <TagPicker label={t('tagsToRemove')} skipIds={remove.map((x) => x.id)} onPick={(x) => setRemove([...remove, x])} />
        <div className="row end">
          <button type="button" onClick={onClose}>
            {t('cancel')}
          </button>
          <button type="button" className="primary" disabled={busy || (add.length === 0 && remove.length === 0)} onClick={() => void apply()}>
            {t('save')}
          </button>
        </div>
      </div>
    </Dialog>
  );
}

export function AddToSetDialog({ ids, onClose, onDone }: { ids: number[]; onClose: () => void; onDone: () => void }) {
  const sets = useRemote(async () => (await call(api.GET('/sets'))).items, []);
  const [creating, setCreating] = useState(false);

  async function addTo(set: SetInfo) {
    let changed = 0;
    let skipped = 0;
    try {
      for (const part of chunks(ids, MAX_IDS)) {
        const r = await call(api.POST('/sets/{id}/items', { params: { path: { id: set.id } }, body: { action: 'add', selection: { asset_ids: part } } }));
        changed += r.changed;
        skipped += r.skipped;
      }
      toast(t('addedToSet', { changed, skipped, name: set.name }));
      onDone();
      onClose();
    } catch (e) {
      toastError(errorMessage(e));
    }
  }

  if (creating) return <SetEditor set={null} onClose={() => setCreating(false)} onSaved={(s) => void addTo(s)} />;
  return (
    <Dialog title={t('addToSet')} onClose={onClose}>
      <div className="stack">
        <button type="button" onClick={() => setCreating(true)}>
          + {t('newSet')}
        </button>
        {sets.data?.length === 0 && <p className="hint">{t('noSets')}</p>}
        <ul className="plain">
          {sets.data?.map((s) => (
            <li key={s.id}>
              <button type="button" className="set-open" onClick={() => void addTo(s)}>
                <span dir="auto" className="name">
                  {s.name}
                </span>
                <span className="count">{s.asset_count}</span>
              </button>
            </li>
          ))}
        </ul>
      </div>
    </Dialog>
  );
}
