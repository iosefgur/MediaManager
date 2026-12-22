import { useEffect } from 'react';

import { t } from '../i18n/strings';
import { formatNumber } from '../lib/format';
import { useLive } from '../state/events';
import { sourceName, useNames } from '../state/names';
import { checkScanReport, markScansSeen, showNotice, useScanNotice } from '../state/scanReport';

const REFRESH_MS = 10_000;
const DEBOUNCE_MS = 5_000;

/** What the notice says: "12 new photos, 3 changed". */
export function noticeText(added: number, changed: number, videosAdded = 0): string {
  const parts: string[] = [];
  const videos = Math.min(Math.max(videosAdded, 0), added);
  const photos = added - videos;
  if (videos > 0 && photos > 0) {
    const v = videos === 1 ? t('scanNoticeVideos1') : t('scanNoticeVideos', { count: formatNumber(videos) });
    parts.push(photos === 1 ? t('scanNoticeAddedAnd1', { videos: v }) : t('scanNoticeAddedAnd', { photos: formatNumber(photos), videos: v }));
  } else if (videos > 0) {
    parts.push(videos === 1 ? t('scanNoticeNewVideos1') : t('scanNoticeNewVideos', { count: formatNumber(videos) }));
  } else if (added > 0) parts.push(added === 1 ? t('scanNoticeAdded1') : t('scanNoticeAdded', { count: formatNumber(added) }));
  if (changed > 0) parts.push(t('scanNoticeChanged', { count: formatNumber(changed) }));
  return parts.join(', ');
}

/** Tells every user about new or changed photos found by scans, with a way to list them. */
export function ScanNotice() {
  const notice = useScanNotice((s) => s.notice);
  const jobs = useLive((s) => s.jobs);
  const folders = useNames((s) => s.folders);
  const waiting = (notice?.processing ?? 0) > 0;
  const jobsKey = `${jobs.queued}/${jobs.running}/${jobs.failed}`;

  // The "still processing" count only changes when the report is fetched: ask again every 10 s,
  // and 5 s after the job counts change (a later change restarts the wait).
  useEffect(() => {
    if (!waiting) return;
    const id = setInterval(() => void checkScanReport(), REFRESH_MS);
    return () => clearInterval(id);
  }, [waiting]);
  useEffect(() => {
    if (!waiting) return;
    const id = setTimeout(() => void checkScanReport(), DEBOUNCE_MS);
    return () => clearTimeout(id);
  }, [waiting, jobsKey]);

  if (!notice) return null;
  // With more than one source the notice says which source found what, and "Show" opens that source's photos.
  const split = notice.bySource.length > 1;
  return (
    <div className="scan-notice" role="status" aria-label={t('scanNoticeLabel')} data-testid="scan-notice">
      {split ? (
        <ul className="plain scan-sources" data-testid="scan-sources">
          {notice.bySource.map((b) => (
            <li key={b.source_id} data-testid="scan-source" data-source-id={b.source_id}>
              <span dir="auto">
                <strong>{sourceName(folders, b.source_id) ?? t('sourceUnknown')}</strong>: {noticeText(b.photos_added, b.photos_changed, b.videos_added)}
              </span>
              <button type="button" data-testid="scan-show-source" onClick={() => showNotice(notice, b.source_id)}>
                {t('scanShow')}
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <span dir="auto">{noticeText(notice.added, notice.changed, notice.videosAdded)}</span>
      )}
      {notice.processing > 0 && (
        <span className="meta" data-testid="scan-processing">
          {t('scanNoticeProcessing', { count: formatNumber(notice.processing) })}
        </span>
      )}
      <button type="button" className="primary" data-testid="scan-show" onClick={() => showNotice(notice)}>
        {split ? t('scanShowAll') : t('scanShow')}
      </button>
      <button type="button" className="icon-btn" data-testid="scan-dismiss" aria-label={t('scanDismiss')} title={t('scanDismiss')} onClick={() => markScansSeen(notice.through)}>
        ×
      </button>
    </div>
  );
}
