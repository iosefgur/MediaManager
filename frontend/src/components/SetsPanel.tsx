import { useEffect, useRef, useState, type FormEvent } from 'react';

import { api, call } from '../api/client';
import { ApiError, errorMessage } from '../api/errors';
import type { AssetSummary, SetInfo } from '../api/types';
import { getOrigin } from '../api/transport';
import { fetchAll } from '../data/queries';
import { useRemote } from '../data/useRemote';
import { t } from '../i18n/strings';
import { canChangeSet } from '../lib/permissions';
import { useBrowse } from '../state/browse';
import { showMenu, type MenuItem } from '../state/contextMenu';
import { useNames } from '../state/names';
import { useLive } from '../state/events';
import { useSession } from '../state/session';
import { defaultSaverSettings, saverInstall, saverRemove, saverSettingsGet, saverStatus, type SaverStatus } from '../platform/screensaver';
import { toast, toastError } from '../state/toast';
import { Dialog } from './Dialog';
import { Slideshow } from './Slideshow';

export function SetEditor({ set, onClose, onSaved }: { set: SetInfo | null; onClose: () => void; onSaved: (s: SetInfo) => void }) {
  const [name, setName] = useState(set?.name ?? '');
  const [description, setDescription] = useState(set?.description ?? '');
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    try {
      const saved = set
        ? await call(api.PATCH('/sets/{id}', { params: { path: { id: set.id } }, body: { revision: set.revision, name, description } }))
        : await call(api.POST('/sets', { body: { name, description } }));
      onSaved(saved);
      onClose();
    } catch (err) {
      setError(errorMessage(err));
    }
  }

  return (
    <Dialog title={set ? t('renameSet') : t('newSet')} onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <label>
          {t('setName')}
          <input data-testid="set-name" value={name} onChange={(e) => setName(e.target.value)} dir="auto" required maxLength={200} />
        </label>
        <label>
          {t('setDescription')}
          <textarea value={description} onChange={(e) => setDescription(e.target.value)} dir="auto" maxLength={2000} rows={3} />
        </label>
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

interface MenuProps {
  set: SetInfo;
  canEdit: boolean;
  saverInstalled: boolean;
  onPlay: () => void;
  onSaver: () => void;
  onRemoveSaver: () => void;
  onRename: () => void;
  onDelete: () => void;
}

function SetMenu({ set, canEdit, saverInstalled, onPlay, onSaver, onRemoveSaver, onRename, onDelete }: MenuProps) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLSpanElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (!box.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation();
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey, true);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey, true);
    };
  }, [open]);

  const item = (id: string, label: string, run: () => void, danger = false) => (
    <button type="button" role="menuitem" data-testid={`set-menu-${id}`} className={danger ? 'danger' : undefined} onClick={() => { setOpen(false); run(); }}>
      {label}
    </button>
  );

  return (
    <span className="set-menu" ref={box}>
      <button type="button" className="icon-btn" data-testid="set-menu-button" aria-haspopup="menu" aria-expanded={open} aria-label={t('setMenu', { name: set.name })} onClick={() => setOpen((v) => !v)}>
        ⋯
      </button>
      {open && (
        <div className="menu" role="menu" data-testid="set-menu" aria-label={t('setMenu', { name: set.name })}>
          {item('play', t('playSlideshow'), onPlay)}
          {item('screensaver', t('useAsScreensaver'), onSaver)}
          {saverInstalled && item('remove-screensaver', t('removeScreensaver'), onRemoveSaver)}
          {canEdit && item('rename', t('renameSet'), onRename)}
          {canEdit && item('delete', t('delete'), onDelete, true)}
        </div>
      )}
    </span>
  );
}

export function SetsPanel() {
  const setsEpoch = useLive((s) => s.setsEpoch);
  const me = useSession((s) => s.user);
  const currentSet = useBrowse((s) => s.filter.set_id);
  const openSet = useBrowse((s) => s.openSet);
  const closeSet = useBrowse((s) => s.closeSet);
  const sets = useRemote(async () => (await call(api.GET('/sets'))).items, [setsEpoch]);
  const [editing, setEditing] = useState<SetInfo | null | 'new'>(null);
  const [deleting, setDeleting] = useState<SetInfo | null>(null);
  const [playing, setPlaying] = useState<AssetSummary[] | null>(null);
  const [saverFor, setSaverFor] = useState<SetInfo | null>(null);
  const [removingSaver, setRemovingSaver] = useState(false);
  const [saver, setSaver] = useState<SaverStatus | null>(null);

  useEffect(() => {
    void saverStatus().then(setSaver).catch(() => setSaver(null));
  }, []);
  useEffect(() => {
    if (sets.data) useNames.getState().addSets(sets.data);
  }, [sets.data]);

  async function play(set: SetInfo) {
    try {
      const items = await fetchAll({ set_id: set.id, versions: 'latest', media_kind: 'image' }, 'set_order');
      setPlaying(items);
    } catch (e) {
      toastError(errorMessage(e));
    }
  }

  async function installSaver(set: SetInfo) {
    try {
      const old = await saverSettingsGet();
      await saverInstall({ ...defaultSaverSettings, ...(old ?? {}), server: getOrigin(), set_id: set.id, set_name: set.name });
      setSaver(await saverStatus());
      toast(t('screensaverInstalled'));
    } catch (e) {
      toastError(String(e instanceof Error ? e.message : e));
    }
    setSaverFor(null);
  }

  async function removeSaver() {
    try {
      await saverRemove();
      setSaver(await saverStatus());
      toast(t('screensaverRemoved'));
    } catch (e) {
      toastError(String(e instanceof Error ? e.message : e));
    }
    setRemovingSaver(false);
  }

  async function confirmDelete(set: SetInfo) {
    try {
      await call(api.DELETE('/sets/{id}', { params: { path: { id: set.id }, query: { revision: set.revision } } }));
      if (currentSet === set.id) closeSet();
      setDeleting(null);
      sets.reload();
    } catch (e) {
      toastError(errorMessage(e));
      if (e instanceof ApiError && e.code === 'revision_conflict') sets.reload();
      setDeleting(null);
    }
  }

  function setMenu(s: SetInfo): MenuItem[] {
    const canEdit = canChangeSet(me);
    return [
      { id: 'set-open', label: t('openSet'), onSelect: () => openSet(s.id) },
      { id: 'set-play', label: t('playSlideshow'), onSelect: () => void play(s) },
      { id: 'set-saver', label: t('useAsScreensaver'), onSelect: () => (saver ? setSaverFor(s) : toastError(t('screensaverDesktopOnly'))) },
      ...(saver?.installed ? [{ id: 'set-unsaver', label: t('removeScreensaver'), onSelect: () => setRemovingSaver(true) }] : []),
      ...(canEdit
        ? [
            { id: 'set-sep', separator: true },
            { id: 'set-rename', label: t('renameSet'), onSelect: () => setEditing(s) },
            { id: 'set-delete', label: t('delete'), danger: true, onSelect: () => setDeleting(s) },
          ]
        : []),
    ];
  }

  return (
    <div className="sets-panel" data-testid="sets-panel">
      <button type="button" data-testid="set-new" onClick={() => setEditing('new')}>
        + {t('newSet')}
      </button>
      {sets.data?.length === 0 && <p className="hint">{t('noSets')}</p>}
      <ul className="plain">
        {sets.data?.map((s) => (
          <li key={s.id} data-testid="set-row" data-set-id={s.id} className={`set-row${currentSet === s.id ? ' current' : ''}`} onContextMenu={(e) => showMenu(e, setMenu(s))}>
            <button type="button" className="set-open" onClick={() => openSet(s.id)} aria-pressed={currentSet === s.id}>
              <span dir="auto" className="name">
                {s.name}
              </span>
              <span className="count">{s.asset_count}</span>
            </button>
            <SetMenu
              set={s}
              canEdit={canChangeSet(me)}
              saverInstalled={saver?.installed ?? false}
              onPlay={() => void play(s)}
              onSaver={() => (saver ? setSaverFor(s) : toastError(t('screensaverDesktopOnly')))}
              onRemoveSaver={() => setRemovingSaver(true)}
              onRename={() => setEditing(s)}
              onDelete={() => setDeleting(s)}
            />
          </li>
        ))}
      </ul>
      {editing && (
        <SetEditor
          set={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={(s) => {
            sets.reload();
            if (editing === 'new') openSet(s.id);
          }}
        />
      )}
      {playing && <Slideshow items={playing} onClose={() => setPlaying(null)} />}
      {saverFor && (
        <Dialog title={t('screensaverConfirmTitle', { name: saverFor.name })} onClose={() => setSaverFor(null)}>
          <p dir="auto" data-testid="screensaver-confirm-text">
            {t('screensaverConfirmBody', { path: saver?.folder || t('screensaverConfirmPath') })}
          </p>
          <div className="row end">
            <button type="button" onClick={() => setSaverFor(null)}>
              {t('cancel')}
            </button>
            <button type="button" className="primary" data-testid="screensaver-confirm" data-autofocus onClick={() => void installSaver(saverFor)}>
              {t('screensaverInstall')}
            </button>
          </div>
        </Dialog>
      )}
      {removingSaver && (
        <Dialog title={t('removeScreensaver')} onClose={() => setRemovingSaver(false)}>
          <p>{t('removeScreensaverConfirm')}</p>
          <div className="row end">
            <button type="button" onClick={() => setRemovingSaver(false)}>
              {t('cancel')}
            </button>
            <button type="button" className="danger" data-testid="screensaver-remove-confirm" data-autofocus onClick={() => void removeSaver()}>
              {t('removeScreensaver')}
            </button>
          </div>
        </Dialog>
      )}
      {deleting && (
        <Dialog title={t('deleteSet', { name: deleting.name })} onClose={() => setDeleting(null)}>
          <p dir="auto">{t('deleteSetConfirm', { name: deleting.name })}</p>
          <div className="row end">
            <button type="button" onClick={() => setDeleting(null)}>
              {t('cancel')}
            </button>
            <button type="button" className="danger" data-autofocus onClick={() => void confirmDelete(deleting)}>
              {t('delete')}
            </button>
          </div>
        </Dialog>
      )}
    </div>
  );
}
