import { t } from '../i18n/strings';
import { closeBanner, discardSession, keepEditing, saveEdit, useEdit, type EditSession } from '../state/edit';
import { useNav } from '../state/nav';
import { openWorkFolder } from '../platform/editors';
import { toast } from '../state/toast';
import { useUi } from '../state/ui';

function Line({ s }: { s: EditSession }) {
  const name = s.photoName || `#${s.assetId}`;
  const close = () => closeBanner(s.assetId);
  if (s.status === 'editing') {
    const l = s.launched;
    return (
      <>
        <span dir="auto">
          {l?.style === 'app' ? t('editOpenApp', { editor: s.editorName }) : l?.style === 'web' ? t('editOpenWeb', { editor: s.editorName }) : t('editOpenIn', { name, editor: s.editorName })}
        </span>
        {l?.style === 'app' && (
          <>
            <code dir="ltr" className="work-path" title={l.folder} data-testid="edit-folder">{l.folder}</code>
            <button
              type="button"
              data-testid="edit-copy-path"
              onClick={() => void navigator.clipboard?.writeText(l.folder).then(() => toast(t('editPathCopied')), () => undefined)}
            >
              {t('editCopyPath')}
            </button>
            <button type="button" data-testid="edit-open-folder" onClick={() => void openWorkFolder(s.assetId).catch(() => undefined)}>
              {t('editOpenFolder')}
            </button>
          </>
        )}
        {l?.style === 'web' && l.url && <code dir="ltr" className="work-path" data-testid="edit-url">{l.url}</code>}
        <button type="button" data-testid="edit-discard" onClick={() => void discardSession(s.assetId)}>{t('editDiscard')}</button>
      </>
    );
  }
  if (s.status === 'ready' || s.status === 'saving') {
    return (
      <>
        <span dir="auto">{t('editEditedIn', { editor: s.editorName })}{s.ready ? ` (${s.ready.name})` : ''}</span>
        {s.error && <span className="error" role="alert">{s.error}</span>}
        <button type="button" className="primary" data-testid="edit-save" disabled={s.status === 'saving'} onClick={() => void saveEdit(s.assetId)}>
          {s.status === 'saving' ? t('editSaving') : t('editSave')}
        </button>
        <button type="button" data-testid="edit-discard" disabled={s.status === 'saving'} onClick={() => void discardSession(s.assetId)}>{t('editDiscard')}</button>
        <button type="button" data-testid="edit-keep" disabled={s.status === 'saving'} onClick={() => keepEditing(s.assetId)}>{t('editKeep')}</button>
      </>
    );
  }
  if (s.status === 'saved') {
    return (
      <>
        <span>{t('editSavedHere')}</span>
        {s.savedId !== null && (
          <button type="button" data-testid="edit-open-new" onClick={() => { useNav.getState().setViewer(s.savedId); close(); }}>{t('editOpenNew')}</button>
        )}
        <button type="button" onClick={close}>{t('close')}</button>
      </>
    );
  }
  if (s.status === 'pending') {
    return (
      <>
        <span>{t('editKeptForLater')}</span>
        <button type="button" onClick={() => { useUi.getState().openSettings('pending'); close(); }}>{t('settingsPending')}</button>
        <button type="button" onClick={close}>{t('close')}</button>
      </>
    );
  }
  return null;
}

/** A quiet bar above the bottom edge about each photo being edited elsewhere. */
export function EditBanner() {
  const byId = useEdit((s) => s.sessions);
  const shown = Object.values(byId).filter((s) => s.status !== 'starting');
  if (shown.length === 0) return null;
  return (
    <div className="edit-banners" data-testid="edit-banners">
      {shown.map((s) => (
        <div key={s.assetId} className="edit-banner" role="status" data-testid="edit-banner" data-status={s.status}>
          <Line s={s} />
        </div>
      ))}
    </div>
  );
}
