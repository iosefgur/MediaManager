import { useEffect, useState } from 'react';

import { api, call } from '../api/client';
import { errorMessage } from '../api/errors';
import type { ScanListItem } from '../api/types';
import { useRemote } from '../data/useRemote';
import { t } from '../i18n/strings';
import { formatNumber } from '../lib/format';
import { useLive } from '../state/events';
import { noticeText } from './ScanNotice';
import { showScanPhotos } from '../state/scanReport';
import { toast, toastError } from '../state/toast';
import { Dialog } from './Dialog';

function Issues({ scanId }: { scanId: number }) {
  const [rows, setRows] = useState<{ relative_path: string; code: string; detail?: string | null }[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loaded, setLoaded] = useState(false);

  async function load(next: string | null) {
    try {
      const page = await call(api.GET('/scans/{id}/issues', { params: { path: { id: scanId }, query: { cursor: next ?? undefined, limit: 100 } } }));
      setRows((old) => (next ? [...old, ...page.items] : page.items));
      setCursor(page.next_cursor);
      setLoaded(true);
    } catch (e) {
      toastError(errorMessage(e));
    }
  }
  useEffect(() => {
    void load(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scanId]);

  return (
    <div className="issues">
      <h4>{t('scanIssues')}</h4>
      {loaded && rows.length === 0 && <p className="hint">{t('scanNoIssues')}</p>}
      <ul className="plain">
        {rows.map((r, i) => (
          <li key={`${r.relative_path}:${i}`}>
            <code dir="auto">{r.relative_path}</code> <span className="meta">{r.code}{r.detail ? `: ${r.detail}` : ''}</span>
          </li>
        ))}
      </ul>
      {cursor && (
        <button type="button" onClick={() => void load(cursor)}>
          {t('loadMore')}
        </button>
      )}
    </div>
  );
}

export function Admin({ onClose }: { onClose: () => void }) {
  const live = useLive((s) => s.scan);
  const scans = useRemote(async () => (await call(api.GET('/scans', { params: { query: { limit: 10 } } }))).items, []);
  const [mass, setMass] = useState(false);
  const [issuesFor, setIssuesFor] = useState<number | null>(null);
  const reloadScans = scans.reload;

  // A scan that just ended or changed.
  useEffect(() => {
    if (live && live.status !== 'running') reloadScans();
  }, [live, reloadScans]);

  async function start() {
    try {
      await call(api.POST('/scans', { body: { allow_mass_missing: mass } }));
      toast(t('scanStarted'));
      scans.reload();
    } catch (e) {
      toastError(errorMessage(e));
    }
  }

  type Row = Omit<ScanListItem, 'photos_added' | 'photos_changed' | 'videos_added' | 'videos_changed'> & { photos_added?: number | null; photos_changed?: number | null; videos_added?: number | null; videos_changed?: number | null };
  // A live update carries no photo counts; keep the listed ones until the list is loaded again.
  const rows: Row[] = (scans.data ?? []).map((s) => (live && live.id === s.id && live.status === 'running' ? { ...s, ...live } : s));
  if (live && !rows.some((s) => s.id === live.id)) rows.unshift(live);

  return (
    <Dialog title={t('adminTitle')} onClose={onClose} wide>
      <div className="stack" data-testid="admin-dialog">
        <div className="row">
          <button type="button" className="primary" onClick={() => void start()}>
            {t('scanStart')}
          </button>
          <label className="check">
            <input type="checkbox" checked={mass} onChange={(e) => setMass(e.target.checked)} />
            {t('scanAllowMassMissing')}
          </label>
        </div>
        <h3>{t('scans')}</h3>
        <ul className="plain scans">
          {rows.map((s) => (
            <li key={s.id}>
              <strong>{t('scanItem', { id: s.id, status: s.status })}</strong>
              <div className="meta">
                {t('scanCounts', {
                  seen: formatNumber(s.files_seen),
                  added: formatNumber(s.files_added),
                  changed: formatNumber(s.files_changed),
                  moved: formatNumber(s.files_moved),
                  missing: formatNumber(s.files_missing),
                  failed: formatNumber(s.files_failed),
                })}
              </div>
              {s.photos_added !== undefined && s.photos_added !== null && s.photos_changed !== undefined && s.photos_changed !== null && s.photos_added + s.photos_changed > 0 && (
                <div className="meta" data-testid={`scan-photos-${s.id}`}>
                  {noticeText(s.photos_added, s.photos_changed)}{' '}
                  <button
                    type="button"
                    className="link"
                    data-testid={`admin-scan-show-${s.id}`}
                    onClick={() => {
                      showScanPhotos(s.id - 1, s.id);
                      onClose();
                    }}
                  >
                    {t('scanShow')}
                  </button>
                </div>
              )}
              {s.error && <div className="warn">{t('scanError', { error: s.error })}</div>}
              {s.files_failed > 0 && (
                <button type="button" className="link" onClick={() => setIssuesFor(issuesFor === s.id ? null : s.id)} aria-expanded={issuesFor === s.id}>
                  {t('scanShowIssues')}
                </button>
              )}
              {issuesFor === s.id && <Issues scanId={s.id} />}
            </li>
          ))}
        </ul>
      </div>
    </Dialog>
  );
}
