import { useEffect, useState } from 'react';

import { formatBytes } from '../lib/format';
import { t, type StringKey } from '../i18n/strings';
import { canChangeFiles } from '../lib/permissions';
import { checkNewEditor, suggestToolId, type LaunchStyle } from '../lib/editors';
import { getPlayer, NO_PLAYER, playerSettable, setPlayer, type PlayerInfo } from '../platform/player';
import { looksLikeExePath } from '../lib/editors';
import { clearWork, editingAvailable, workInfo, type WorkInfo } from '../platform/editors';
import { discardPending, uploadPending } from '../state/edit';
import { refreshStatus } from '../state/events';
import { useEditors } from '../state/editors';
import { pendingFor, usePending } from '../state/pendingEdits';
import { useSession } from '../state/session';
import { toast, toastError } from '../state/toast';
import { useUi, type SettingsTab } from '../state/ui';
import { Dialog } from './Dialog';
import { SourcesTab } from './Sources';

function EditorsTab() {
  const { list, busy } = useEditors();
  const detect = useEditors((s) => s.detect);
  const add = useEditors((s) => s.add);
  const remove = useEditors((s) => s.remove);
  const setDefault = useEditors((s) => s.setDefault);
  const [name, setName] = useState('');
  const [id, setId] = useState('');
  const [idTouched, setIdTouched] = useState(false);
  const [path, setPath] = useState('');
  const [launch, setLaunch] = useState<LaunchStyle>('file');
  const [problem, setProblem] = useState<string | null>(null);
  const [info, setInfo] = useState<WorkInfo | null>(null);
  const desktop = editingAvailable();

  useEffect(() => {
    if (desktop) void workInfo().then(setInfo).catch(() => setInfo(null));
  }, [desktop]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const bad = checkNewEditor({ id, name, path });
    if (bad) {
      setProblem(t(bad === 'name' ? 'editorBadName' : bad === 'toolId' ? 'editorBadId' : 'editorBadPath'));
      return;
    }
    setProblem(null);
    if (await add(id, name.trim(), path.trim().replace(/^"(.*)"$/, '$1'), launch)) {
      setName('');
      setId('');
      setIdTouched(false);
      setPath('');
    }
  }

  async function clear() {
    try {
      await clearWork();
      setInfo(await workInfo());
      toast(t('editWorkCleared'));
    } catch (e) {
      toastError(String(e));
    }
  }

  if (!desktop) return <p className="note">{t('editNeedsDesktop')}</p>;
  return (
    <div className="stack" data-testid="editors-tab">
      <p className="hint">{t('editorsHelp')}</p>
      {list.editors.length === 0 && <p>{t('editorsNone')}</p>}
      <ul className="plain editor-list" aria-label={t('settingsEditors')}>
        {list.editors.map((e) => (
          <li key={e.id} className="editor-row" data-testid="editor-row" data-editor-id={e.id}>
            {/* The name is inside the label, in nested spans. */}
            {/* eslint-disable-next-line jsx-a11y/label-has-associated-control */}
            <label className="check">
              <input type="radio" name="default-editor" checked={list.default === e.id} onChange={() => void setDefault(e.id)} />
              <span dir="auto"><strong>{e.name}</strong> <code>{e.id}</code> <span className="meta">{t(`launch_${e.launch}` as StringKey)}</span></span>
            </label>
            <span className="meta" dir="ltr" title={e.path}>{e.path}</span>
            {!e.detected && (
              <button type="button" className="link danger" onClick={() => void remove(e.id)}>
                {t('remove')}
              </button>
            )}
          </li>
        ))}
      </ul>
      <div className="row">
        <button type="button" data-testid="editors-detect" disabled={busy} onClick={() => void detect()}>
          {busy ? t('loading') : t('editorsDetect')}
        </button>
        {list.default && (
          <button type="button" onClick={() => void setDefault(null)}>
            {t('editorsNoDefault')}
          </button>
        )}
      </div>
      <form className="stack" onSubmit={(e) => void submit(e)} data-testid="editor-add-form">
        <h3>{t('editorsAdd')}</h3>
        <label>
          {t('editorName')}
          <input
            data-testid="editor-name"
            value={name}
            maxLength={60}
            dir="auto"
            onChange={(e) => {
              setName(e.target.value);
              if (!idTouched) setId(suggestToolId(e.target.value));
            }}
          />
        </label>
        <label>
          {t('editorToolId')}
          <input data-testid="editor-id" value={id} maxLength={20} dir="ltr" onChange={(e) => { setId(e.target.value); setIdTouched(true); }} />
        </label>
        <label>
          {t('editorPath')}
          <input data-testid="editor-path" value={path} dir="ltr" placeholder="C:\Program Files\Tool\tool.exe" onChange={(e) => setPath(e.target.value)} />
        </label>
        <label>
          {t('editorLaunch')}
          <select data-testid="editor-launch" value={launch} onChange={(e) => setLaunch(e.target.value as LaunchStyle)}>
            <option value="file">{t('launch_file')}</option>
            <option value="app">{t('launch_app')}</option>
            <option value="web">{t('launch_web')}</option>
          </select>
        </label>
        {problem && <p className="error" role="alert">{problem}</p>}
        <div className="row end">
          <button type="submit" className="primary" data-testid="editor-add">{t('editorsAddButton')}</button>
        </div>
      </form>
      <section className="stack">
        <h3>{t('editWorkFolder')}</h3>
        <p className="meta">{info ? t('editWorkInfo', { files: info.files, size: formatBytes(info.bytes) }) : ''}</p>
        <div className="row">
          <button type="button" data-testid="edit-clear-work" disabled={!info || info.files === 0} onClick={() => void clear()}>
            {t('editClearWork')}
          </button>
        </div>
      </section>
    </div>
  );
}

/** The program that plays videos. Everyone may choose it: it only concerns this PC. */
export function PlayerTab() {
  const desktop = playerSettable();
  const [info, setInfo] = useState<PlayerInfo>(NO_PLAYER);
  const [path, setPath] = useState('');
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    if (desktop) void getPlayer().then(setInfo).catch(() => setInfo(NO_PLAYER));
  }, [desktop]);

  async function choose(next: string | null) {
    try {
      const got = await setPlayer(next);
      setInfo(got);
      setProblem(null);
      setPath('');
      if (next === null && !got.path) setProblem(t('playerDetectNone'));
      else toast(t('playerSaved'));
    } catch (e) {
      setProblem(typeof e === 'string' ? e : t('err_unknown'));
    }
  }

  function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!looksLikeExePath(path)) {
      setProblem(t('playerBadPath'));
      return;
    }
    void choose(path.trim().replace(/^"(.*)"$/, '$1'));
  }

  if (!desktop) return <p className="note" data-testid="player-tab">{t('playerBrowserNote')}</p>;
  return (
    <div className="stack" data-testid="player-tab">
      <p className="hint">{t('playerHelp')}</p>
      <p data-testid="player-current">
        {info.path ? (
          <>
            <strong>{t('playerCurrent')}:</strong> <span dir="ltr">{info.path}</span>
            {!info.exists && <span className="error"> {t('videoPlayerMissing')}</span>}
          </>
        ) : (
          t('playerNone')
        )}
      </p>
      <div className="row">
        <button type="button" data-testid="player-detect" onClick={() => void choose(null)}>
          {t('playerDetect')}
        </button>
      </div>
      <form className="stack" onSubmit={submit} data-testid="player-form">
        <label>
          {t('playerPath')}
          <input data-testid="player-path" value={path} dir="ltr" placeholder="C:\Program Files\Player\player.exe" onChange={(e) => setPath(e.target.value)} />
        </label>
        {problem && <p className="error" role="alert">{problem}</p>}
        <div className="row end">
          <button type="submit" className="primary" data-testid="player-save">{t('playerSave')}</button>
        </div>
      </form>
    </div>
  );
}

function PendingTab() {
  const items = usePending((s) => s.items);
  const userId = useSession((s) => s.user?.id);
  const mine = pendingFor(items, userId);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    void refreshStatus();
  }, []);

  return (
    <div className="stack" data-testid="pending-tab">
      <p className="hint">{t('pendingHelp')}</p>
      {mine.length === 0 && <p>{t('pendingNone')}</p>}
      <ul className="plain editor-list">
        {mine.map((p) => (
          <li key={p.id} className="editor-row" data-testid="pending-row">
            <span dir="auto">
              <strong>{p.photoName || `#${p.assetId}`}</strong> · {p.toolName} · {formatBytes(p.size)}
            </span>
            <span className="row">
              <button
                type="button"
                className="primary"
                disabled={busy !== null}
                data-testid="pending-upload"
                onClick={() => {
                  setBusy(p.id);
                  void uploadPending(p).then((ok) => {
                    setBusy(null);
                    if (ok) toast(t('editSavedHere'));
                  });
                }}
              >
                {busy === p.id ? t('editSaving') : t('pendingUpload')}
              </button>
              <button type="button" className="danger" disabled={busy !== null} data-testid="pending-discard" onClick={() => void discardPending(p)}>
                {t('editDiscard')}
              </button>
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

export function Settings() {
  const tab = useUi((s) => s.settings);
  const open = useUi((s) => s.openSettings);
  const admin = canChangeFiles(useSession((x) => x.user));
  if (!tab) return null;
  const tabs: { id: SettingsTab; label: string }[] = [
    ...(admin ? [{ id: 'editors' as const, label: t('settingsEditors') }] : []),
    ...(admin ? [{ id: 'sources' as const, label: t('settingsSources') }] : []),
    { id: 'player', label: t('settingsPlayer') },
    { id: 'pending', label: t('settingsPending') },
  ];
  return (
    <Dialog title={t('settings')} onClose={() => open(null)} wide>
      <div role="tablist" aria-label={t('settings')} className="tabs">
        {tabs.map((x) => (
          <button key={x.id} type="button" role="tab" aria-selected={tab === x.id} data-testid={`settings-tab-${x.id}`} onClick={() => open(x.id)}>
            {x.label}
          </button>
        ))}
      </div>
      <div role="tabpanel" className="settings-panel">
        {tab === 'editors' && admin ? <EditorsTab /> : tab === 'sources' && admin ? <SourcesTab /> : tab === 'player' ? <PlayerTab /> : <PendingTab />}
      </div>
    </Dialog>
  );
}
