import { t } from '../i18n/strings';
import { formatNumber } from '../lib/format';
import { useLive } from '../state/events';
import { sourceName, useNames } from '../state/names';
import { useSession } from '../state/session';

/**
 * Background status as a small indicator in the top bar: coloured dots, with words only for what
 * needs attention. The full sentences are always there for screen readers and as tooltips.
 */
export function StatusBar() {
  const { connection, retryInSeconds, status, scan, jobs } = useLive();
  const isAdmin = useSession((s) => s.user?.role === 'admin');
  const folders = useNames((s) => s.folders);
  const sourceCount = useNames((s) => s.sourceCount);

  const connectionText =
    connection === 'live'
      ? t('statusLive')
      : connection === 'connecting'
        ? t('statusConnecting')
        : connection === 'waiting'
          ? t('statusReconnecting', { seconds: retryInSeconds })
          : t('statusOffline');
  const active = jobs.queued + jobs.running;
  const jobsText = active > 0 ? t('jobsWorking', { count: formatNumber(active) }) : t('jobsIdle');

  return (
    <div className="statusbar" role="status" aria-label={t('statusBar')} data-testid="status-indicator">
      <span className={`pill conn ${connection}`} title={connectionText}>
        <span className="dot" aria-hidden="true" />
        <span className={connection === 'live' ? 'sr-only' : undefined}>{connectionText}</span>
      </span>
      {status && (
        <span className={`pill ${status.worker_online ? 'ok' : 'warn'}`} title={status.worker_online ? t('workerOnline') : t('workerOffline')} data-testid="worker-state">
          <span className="dot" aria-hidden="true" />
          <span className="pill-short" aria-hidden="true">
            {status.worker_online ? t('workerOnlineShort') : t('workerOfflineShort')}
          </span>
          <span className="sr-only">{status.worker_online ? t('workerOnline') : t('workerOffline')}</span>
        </span>
      )}
      {status && !status.library_available && (
        <span className="pill warn" data-testid="library-unavailable">
          {sourceCount > 1 && status.unavailable_source_ids.length > 0
            ? t('sourcesUnavailable', { names: status.unavailable_source_ids.map((id) => sourceName(folders, id) ?? `#${id}`).join(', ') })
            : t('libraryUnavailable')}
        </span>
      )}
      {status && !status.video_tools_available && isAdmin && (
        <span className="pill warn" data-testid="video-tools-missing">
          {t('videoToolsMissing')}
        </span>
      )}
      {status && status.library_available && !status.library_writable && (
        <span className="pill" title={t('libraryReadOnlyHelp')} data-testid="library-readonly">
          {t('libraryReadOnly')}
        </span>
      )}
      {scan?.status === 'running' && (
        <span className="pill busy" aria-live="off" data-testid="scan-progress">
          {isAdmin
            ? t('scanRunning', { seen: formatNumber(scan.files_seen), added: formatNumber(scan.files_added) })
            : t('scanProgress', { seen: formatNumber(scan.files_seen) })}
        </span>
      )}
      {jobs.failed > 0 && <span className="pill warn">{t('jobsFailed', { count: jobs.failed })}</span>}
      <span className={`pill jobs${active > 0 ? ' busy' : ''}`} title={jobsText}>
        <span className={active > 0 ? undefined : 'sr-only'}>{jobsText}</span>
      </span>
    </div>
  );
}
