import { useCallback, useEffect, useState } from 'react';

import { api, call } from '../api/client';
import type { ServerFolder, ServerFolderList, Source, SourceScope, SourceScopePreview } from '../api/types';
import { t } from '../i18n/strings';
import { formatNumber } from '../lib/format';
import { ApiError } from '../api/errors';
import { reasonText, sourceErrorText } from '../lib/sourceErrors';
import { useLive } from '../state/events';
import { useFolders } from '../state/folders';
import { loadSources, useSources } from '../state/sources';
import { toast } from '../state/toast';
import { Dialog } from './Dialog';
import { folderTotal } from './FolderTree';

const DEFAULT_FIRST_YEAR = 1997;

function whenText(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString() : t('sourceNeverChecked');
}

function scopeText(s: { scope: SourceScope; first_year: number | null }): string {
  return s.scope === 'year_folders' ? t('scopeYears', { year: s.first_year ?? DEFAULT_FIRST_YEAR }) : t('scopeEverything');
}

/** The folder browser of the server: starting points, then folders by name. Choosing a folder returns it. */
export function ServerFolderBrowser({ onChoose }: { onChoose: (folder: { path: string; name: string; entry: ServerFolder | null }) => void }) {
  const [list, setList] = useState<ServerFolderList | null>(null);
  const [current, setCurrent] = useState<ServerFolder | null>(null);
  const [typed, setTyped] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [checking, setChecking] = useState(false);

  const open = useCallback(async (path: string | null, entry: ServerFolder | null) => {
    setBusy(true);
    setError(null);
    try {
      const res = await call(api.GET('/server-folders', { params: { query: path === null ? {} : { path } } }));
      setList(res);
      setCurrent(entry);
      setTyped(res.path ?? '');
      // A folder reached by a typed path or "Up" has no row to say whether it can be added: find it in its parent's listing.
      if (entry === null && res.path !== null) {
        setChecking(true);
        try {
          const up = await call(api.GET('/server-folders', { params: { query: res.parent_path ? { path: res.parent_path } : {} } }));
          const want = res.path.toLowerCase();
          setCurrent(up.items.find((f) => f.path.toLowerCase() === want) ?? null);
        } catch {
          // Not found there: the server decides when the folder is added.
        } finally {
          setChecking(false);
        }
      }
    } catch (e) {
      setError(sourceErrorText(e));
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => {
    void open(null, null);
  }, [open]);

  return (
    <div className="stack" data-testid="folder-browser">
      <form
        className="row"
        onSubmit={(e) => {
          e.preventDefault();
          if (typed.trim()) void open(typed.trim(), null);
          else void open(null, null);
        }}
      >
        <input data-testid="browse-path" aria-label={t('browsePath')} placeholder="D:\Photos  \\server\share" value={typed} dir="ltr" onChange={(e) => setTyped(e.target.value)} style={{ flex: 1 }} />
        <button type="submit" data-testid="browse-go" disabled={busy}>{t('browseGo')}</button>
      </form>
      <div className="row">
        <button type="button" data-testid="browse-start" disabled={busy || !list || list.path === null} onClick={() => void open(null, null)}>
          {t('browseStart')}
        </button>
        <button type="button" data-testid="browse-up" disabled={busy || !list?.parent_path} onClick={() => list?.parent_path && void open(list.parent_path, null)}>
          {t('browseUp')}
        </button>
        {list?.path && (
          <>
            <code dir="ltr" className="meta" data-testid="browse-current">{list.path}</code>
            <button
              type="button"
              className="primary"
              data-testid="browse-choose-current"
              disabled={checking || (current !== null && !current.can_add && current.removed_source_id === null)}
              onClick={() => onChoose({ path: list.path!, name: current?.name ?? '', entry: current })}
            >
              {t('browseChooseThis')}
            </button>
          </>
        )}
      </div>
      {current && !current.can_add && current.removed_source_id === null && <p className="hint" data-testid="browse-reason">{reasonText(current.reason)}</p>}
      {error && <p className="error" role="alert" data-testid="browse-error">{error}</p>}
      <ul className="plain editor-list" aria-label={t('browseList')} data-testid="browse-list">
        {list?.items.length === 0 && <li className="hint">{t('browseEmpty')}</li>}
        {list?.items.map((f) => (
          <li key={f.path} className="editor-row" data-testid="browse-row">
            <button type="button" className="link" dir="auto" data-testid="browse-open" onClick={() => void open(f.path, f)}>
              {f.name}
            </button>
            <span className="row">
              {f.removed_source_id !== null && <span className="meta" data-testid="browse-restore">{t('browseWasSource')}</span>}
              {!f.can_add && f.removed_source_id === null && <span className="meta" data-testid="browse-row-reason">{reasonText(f.reason)}</span>}
              <button
                type="button"
                data-testid="browse-choose"
                disabled={!f.can_add}
                onClick={() => onChoose({ path: f.path, name: f.name, entry: f })}
              >
                {f.removed_source_id !== null ? t('browseBringBack') : t('browseChoose')}
              </button>
            </span>
          </li>
        ))}
      </ul>
      {list?.truncated && <p className="hint" data-testid="browse-truncated">{t('browseTruncated')}</p>}
    </div>
  );
}

function ScopeFields({ scope, setScope, year, setYear }: { scope: SourceScope; setScope: (s: SourceScope) => void; year: string; setYear: (y: string) => void }) {
  return (
    <fieldset className="stack">
      <legend>{t('sourceScope')}</legend>
      <label className="check">
        <input type="radio" name="source-scope" data-testid="scope-everything" checked={scope === 'everything'} onChange={() => setScope('everything')} />
        <span>{t('scopeEverythingHelp')}</span>
      </label>
      <label className="check">
        <input type="radio" name="source-scope" data-testid="scope-years" checked={scope === 'year_folders'} onChange={() => setScope('year_folders')} />
        <span>{t('scopeYearsHelp')}</span>
      </label>
      {scope === 'year_folders' && (
        <label>
          {t('sourceFirstYear')}
          <input data-testid="scope-first-year" inputMode="numeric" value={year} dir="ltr" onChange={(e) => setYear(e.target.value)} />
        </label>
      )}
    </fieldset>
  );
}

function parseYear(text: string): number | null {
  const n = Number(text.trim());
  return Number.isInteger(n) && n >= 1800 && n <= 2999 ? n : null;
}

function AddSource({ onClose }: { onClose: () => void }) {
  const [picked, setPicked] = useState<{ path: string; name: string; entry: ServerFolder | null } | null>(null);
  const [name, setName] = useState('');
  const [scope, setScope] = useState<SourceScope>('everything');
  const [year, setYear] = useState(String(DEFAULT_FIRST_YEAR));
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const restoring = picked?.entry?.removed_source_id != null;

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    if (!picked) return;
    const first = parseYear(year);
    if (!restoring && scope === 'year_folders' && first === null) {
      setProblem(t('sourceErr_year'));
      return;
    }
    setBusy(true);
    setProblem(null);
    try {
      // A removed source with this folder comes back with its old name and scope, so send neither.
      const body = restoring
        ? { path: picked.path }
        : { path: picked.path, ...(name.trim() ? { name: name.trim() } : {}), scope, ...(scope === 'year_folders' && first !== null ? { first_year: first } : {}) };
      const res = await call(api.POST('/sources', { body }));
      toast(res.restored ? t('sourceRestored', { name: res.name }) : t('sourceAdded', { name: res.name }));
      void loadSources();
      onClose();
    } catch (err) {
      setProblem(sourceErrorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog title={t('sourceAddTitle')} onClose={onClose} wide>
      {!picked ? (
        <div className="stack">
          <p className="hint">{t('sourceAddHelp')}</p>
          <ServerFolderBrowser onChoose={(f) => { setPicked(f); setName(''); setProblem(null); }} />
        </div>
      ) : (
        <form className="stack" onSubmit={(e) => void submit(e)} data-testid="source-add-form">
          <p>
            <code dir="ltr" data-testid="source-picked">{picked.path}</code>
          </p>
          {restoring ? (
            <p className="hint" data-testid="source-restore-note">{t('sourceRestoreNote')}</p>
          ) : (
            <>
              <label>
                {t('sourceName')}
                <input data-testid="source-name" value={name} maxLength={100} dir="auto" placeholder={picked.name} onChange={(e) => setName(e.target.value)} />
              </label>
              <ScopeFields scope={scope} setScope={setScope} year={year} setYear={setYear} />
              <p className="hint">{t('sourceReadOnlyNote')}</p>
            </>
          )}
          {problem && <p className="error" role="alert" data-testid="source-error">{problem}</p>}
          <div className="row end">
            <button type="button" onClick={() => setPicked(null)}>{t('sourceBack')}</button>
            <button type="submit" className="primary" data-testid="source-add" disabled={busy}>
              {restoring ? t('browseBringBack') : t('sourceAddButton')}
            </button>
          </div>
        </form>
      )}
    </Dialog>
  );
}

function ScopeCounts({ p }: { p: SourceScopePreview }) {
  const lines: string[] = [];
  if (p.hide_images + p.hide_videos > 0) lines.push(t('scopeHides', { images: formatNumber(p.hide_images), videos: formatNumber(p.hide_videos) }));
  if (p.show_images + p.show_videos > 0) lines.push(t('scopeShows', { images: formatNumber(p.show_images), videos: formatNumber(p.show_videos) }));
  if (lines.length === 0) lines.push(t('scopeNoChange'));
  return (
    <>
      {lines.map((l) => (
        <p key={l} data-testid="scope-counts">{l}</p>
      ))}
    </>
  );
}

function EditSource({ source, onClose }: { source: Source; onClose: () => void }) {
  const [name, setName] = useState(source.name);
  const [path, setPath] = useState(source.path ?? '');
  const [scope, setScope] = useState<SourceScope>(source.scope);
  const [year, setYear] = useState(String(source.first_year ?? DEFAULT_FIRST_YEAR));
  const [browsing, setBrowsing] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [preview, setPreview] = useState<SourceScopePreview | null>(null);
  const [previewing, setPreviewing] = useState(false);
  const [previewFailed, setPreviewFailed] = useState(false);
  const [bump, setBump] = useState(0);

  const firstYear = parseYear(year);
  const scopeChanged = scope !== source.scope || (scope === 'year_folders' && firstYear !== source.first_year);
  const scopeValid = scope === 'everything' || firstYear !== null;

  // Count what the new scope hides and shows again, a moment after the choice stops changing.
  useEffect(() => {
    setPreview(null);
    setPreviewFailed(false);
    if (!scopeChanged || !scopeValid) {
      setPreviewing(false);
      return;
    }
    setPreviewing(true);
    const ctl = new AbortController();
    const timer = setTimeout(() => {
      const query = scope === 'year_folders' && firstYear !== null ? { scope, first_year: firstYear } : { scope };
      call(api.GET('/sources/{id}/scope-preview', { params: { path: { id: source.id }, query }, signal: ctl.signal }))
        .then((p) => {
          setPreview(p);
          setPreviewing(false);
        })
        .catch((err) => {
          if (ctl.signal.aborted) return;
          setPreviewing(false);
          setPreviewFailed(true);
          setProblem(sourceErrorText(err));
        });
    }, 400);
    return () => {
      clearTimeout(timer);
      ctl.abort();
    };
  }, [scope, firstYear, scopeChanged, scopeValid, source.id, bump]);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const first = firstYear;
    if (scope === 'year_folders' && first === null) {
      setProblem(t('sourceErr_year'));
      return;
    }
    if (scopeChanged && !preview) return;
    const body: { revision: number; name?: string; path?: string; scope?: SourceScope; first_year?: number } = { revision: scopeChanged && preview ? preview.revision : source.revision };
    if (name.trim() && name.trim() !== source.name) body.name = name.trim();
    if (path.trim() && path.trim() !== (source.path ?? '')) body.path = path.trim();
    if (scopeChanged) {
      body.scope = scope;
      if (scope === 'year_folders' && first !== null) body.first_year = first;
    }
    if (Object.keys(body).length === 1) {
      onClose();
      return;
    }
    setBusy(true);
    setProblem(null);
    try {
      const res = await call(api.PATCH('/sources/{id}', { params: { path: { id: source.id } }, body }));
      toast(res.job_id !== null ? t('sourceUpdatedScan', { name: res.name }) : t('sourceUpdated', { name: res.name }));
      void loadSources();
      onClose();
    } catch (err) {
      if (err instanceof ApiError && err.code === 'conflict' && scopeChanged) {
        // The source changed since the counts were made: count again before saving.
        setProblem(t('scopeChangedBefore'));
        setBump((n) => n + 1);
      } else {
        setProblem(sourceErrorText(err));
      }
      void loadSources();
    } finally {
      setBusy(false);
    }
  }

  const pathChanged = path.trim() !== (source.path ?? '');
  return (
    <Dialog title={t('sourceEditTitle', { name: source.name })} onClose={onClose} wide>
      {browsing ? (
        <ServerFolderBrowser onChoose={(f) => { setPath(f.path); setBrowsing(false); }} />
      ) : (
        <form className="stack" onSubmit={(e) => void submit(e)} data-testid="source-edit-form">
          <label>
            {t('sourceName')}
            <input data-testid="source-name" value={name} maxLength={100} dir="auto" onChange={(e) => setName(e.target.value)} />
          </label>
          <label>
            {t('sourcePath')}
            <input data-testid="source-path" value={path} dir="ltr" onChange={(e) => setPath(e.target.value)} />
          </label>
          <div className="row">
            <button type="button" data-testid="source-browse" onClick={() => setBrowsing(true)}>{t('sourceBrowse')}</button>
          </div>
          {pathChanged && <p className="hint" data-testid="source-path-note">{t('sourcePathNote')}</p>}
          <ScopeFields scope={scope} setScope={setScope} year={year} setYear={setYear} />
          {scopeChanged && (
            <div className="stack" data-testid="scope-preview">
              <p className="hint">{t('sourceScopeNote')}</p>
              {previewing && <p className="hint" data-testid="scope-preview-wait">{t('scopePreviewing')}</p>}
              {previewFailed && (
                <p className="error" role="alert" data-testid="scope-preview-failed">
                  {t('scopePreviewFailed')} <button type="button" onClick={() => setBump((n) => n + 1)}>{t('retry')}</button>
                </p>
              )}
              {preview && <ScopeCounts p={preview} />}
            </div>
          )}
          {problem && <p className="error" role="alert" data-testid="source-error">{problem}</p>}
          <div className="row end">
            <button type="button" onClick={onClose}>{t('cancel')}</button>
            <button type="submit" className="primary" data-testid="source-save" disabled={busy || (scopeChanged && (!scopeValid || preview === null))}>{t('save')}</button>
          </div>
        </form>
      )}
    </Dialog>
  );
}

function RemoveSource({ source, onClose }: { source: Source; onClose: () => void }) {
  const [problem, setProblem] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function remove() {
    setBusy(true);
    setProblem(null);
    try {
      await call(api.DELETE('/sources/{id}', { params: { path: { id: source.id }, query: { revision: source.revision } } }));
      toast(t('sourceRemoved', { name: source.name }));
      void loadSources();
      onClose();
    } catch (err) {
      setProblem(sourceErrorText(err));
      void loadSources();
    } finally {
      setBusy(false);
    }
  }
  return (
    <Dialog title={t('sourceRemoveTitle', { name: source.name })} onClose={onClose}>
      <div className="stack" data-testid="source-remove-dialog">
        <p>{t('sourceRemoveBody')}</p>
        <p className="hint">{t('sourceRemoveKept')}</p>
        {problem && <p className="error" role="alert" data-testid="source-error">{problem}</p>}
        <div className="row end">
          <button type="button" data-autofocus onClick={onClose}>{t('cancel')}</button>
          <button type="button" className="danger" data-testid="source-remove-confirm" disabled={busy} onClick={() => void remove()}>
            {t('sourceRemoveButton')}
          </button>
        </div>
      </div>
    </Dialog>
  );
}

/** Settings, admin only: the folders the server reads. */
export function SourcesTab() {
  const items = useSources((s) => s.items);
  const failed = useSources((s) => s.failed);
  const epoch = useLive((s) => s.sourcesEpoch);
  const unavailable = useLive((s) => s.status?.unavailable_source_ids);
  const roots = useFolders((s) => s.children['null']);
  const [adding, setAdding] = useState(false);
  const [editing, setEditing] = useState<Source | null>(null);
  const [removing, setRemoving] = useState<Source | null>(null);

  useEffect(() => {
    void loadSources();
  }, [epoch]);

  const active = (items ?? []).filter((s) => s.removed_at === null);
  const removed = (items ?? []).filter((s) => s.removed_at !== null);

  async function bringBack(s: Source) {
    if (!s.path) return;
    try {
      const res = await call(api.POST('/sources', { body: { path: s.path } }));
      toast(t('sourceRestored', { name: res.name }));
      void loadSources();
    } catch (e) {
      toast(sourceErrorText(e));
    }
  }

  return (
    <div className="stack" data-testid="sources-tab">
      <p className="hint">{t('sourcesHelp')}</p>
      {failed && <p className="error" role="alert">{t('sourcesFailed')}</p>}
      {items !== null && active.length === 0 && <p>{t('sourcesNone')}</p>}
      <ul className="plain editor-list" aria-label={t('settingsSources')}>
        {active.map((s) => {
          const root = roots?.find((r) => r.id === s.root_folder_id);
          const down = !s.available || unavailable?.includes(s.id) === true;
          return (
            <li key={s.id} className="editor-row" data-testid="source-row" data-source-id={s.id}>
              <span dir="auto" className="stack">
                <strong data-testid="source-row-name">{s.name}</strong>
                <code dir="ltr" className="meta" title={s.path ?? ''} data-testid="source-row-path">{s.path ?? t('sourceNoPath')}</code>
                <span className="meta" data-testid="source-row-scope">{scopeText(s)}</span>
                {root && (
                  <span className="meta" data-testid="source-row-counts">
                    {t('sourceCounts', { count: formatNumber(folderTotal(root)) })}
                  </span>
                )}
                <span className="meta" data-testid="source-row-checked">{t('sourceLastChecked', { when: whenText(s.last_full_scan_at) })}</span>
                {!s.watched && <span className="meta">{t('sourceNotWatched')}</span>}
                {down && (
                  <span className="pill warn" data-testid="source-row-down" title={t('sourceUnavailableHint')}>
                    {t('sourceUnavailable')}
                  </span>
                )}
              </span>
              <span className="row">
                <button type="button" data-testid="source-edit" onClick={() => setEditing(s)}>{t('sourceEdit')}</button>
                <button type="button" className="danger" data-testid="source-remove" onClick={() => setRemoving(s)}>{t('remove')}</button>
              </span>
            </li>
          );
        })}
      </ul>
      <div className="row">
        <button type="button" className="primary" data-testid="source-add-open" onClick={() => setAdding(true)}>{t('sourceAddTitle')}</button>
      </div>
      {removed.length > 0 && (
        <section className="stack">
          <h3>{t('sourcesRemoved')}</h3>
          <ul className="plain editor-list" data-testid="sources-removed">
            {removed.map((s) => (
              <li key={s.id} className="editor-row" data-testid="source-removed-row" data-source-id={s.id}>
                <span dir="auto" className="stack">
                  <strong>{s.name}</strong>
                  <code dir="ltr" className="meta">{s.path ?? ''}</code>
                </span>
                <button type="button" data-testid="source-bring-back" disabled={!s.path} onClick={() => void bringBack(s)}>{t('browseBringBack')}</button>
              </li>
            ))}
          </ul>
        </section>
      )}
      {adding && <AddSource onClose={() => setAdding(false)} />}
      {editing && <EditSource source={editing} onClose={() => setEditing(null)} />}
      {removing && <RemoveSource source={removing} onClose={() => setRemoving(null)} />}
    </div>
  );
}
