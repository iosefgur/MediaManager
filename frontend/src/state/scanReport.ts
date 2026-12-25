import { create } from 'zustand';

import { api, call } from '../api/client';
import { ApiError, errorMessage } from '../api/errors';
import type { AssetFilter, Scan, ScanReport } from '../api/types';
import { t } from '../i18n/strings';
import { loadScanSeen, saveScanSeen } from '../platform/scanSeen';
import { useBrowse } from './browse';
import { useLive } from './events';
import { sourceName, useNames } from './names';
import { toast, toastError } from './toast';

/** New or changed photos that a scan found and the person has not seen yet. */
export interface ScanNotice {
  after: number;
  through: number;
  added: number;
  changed: number;
  /** The videos among `added` and `changed`. */
  videosAdded: number;
  videosChanged: number;
  processing: number;
  /** What each source found, only sources with something; used when there is more than one. */
  bySource: { source_id: number; photos_added: number; photos_changed: number; videos_added: number; videos_changed: number }[];
}

interface NoticeState {
  notice: ScanNotice | null;
}

export const useScanNotice = create<NoticeState>(() => ({ notice: null }));

let scope: string | null = null;
let seq = 0;
let myScanId: number | null = null;

/** Start of a signed-in session: which server and user the remembered scan belongs to. */
export function startScanReports(key: string): void {
  scope = key;
  useScanNotice.setState({ notice: null });
  void checkScanReport();
}

export function stopScanReports(): void {
  scope = null;
  myScanId = null;
  seq++;
  useScanNotice.setState({ notice: null });
}

/** The filter that lists the photos of scans `after` < ID <= `through`. */
export function scanFilter(after: number, through: number, sourceId?: number): AssetFilter {
  // All media: the notice counts the new videos too.
  return { versions: 'latest', found_by_scans: { after, through, ...(sourceId !== undefined ? { source_id: sourceId } : {}) } };
}

/** Ask the server what scans found since the one remembered, and show or update the notice. */
export async function checkScanReport(): Promise<ScanReport | null> {
  const key = scope;
  if (key === null) return null;
  const mine = ++seq;
  const remembered = loadScanSeen(key);
  let report: ScanReport;
  try {
    report = await call(api.GET('/scans/report', { params: { query: remembered === null ? {} : { after: remembered } } }));
  } catch {
    return null; // The next scan.changed or start asks again.
  }
  if (mine !== seq || key !== scope) return null;

  // A scan already under way (started by someone else, or before the app opened) shows its progress.
  const live = useLive.getState().scan;
  if (report.running && (!live || live.id <= report.running.id)) useLive.setState({ scan: report.running });

  const through = report.through_scan_id;
  if (remembered === null) {
    // First start: remember the newest finished scan and announce nothing.
    saveScanSeen(key, through ?? 0);
    return report;
  }
  if (through === null || through <= remembered) return report;
  if (report.photos_added + report.photos_changed > 0) {
    useScanNotice.setState({
      notice: { after: report.after_scan_id, through, added: report.photos_added, changed: report.photos_changed, videosAdded: report.videos_added, videosChanged: report.videos_changed, processing: report.photos_processing, bySource: report.by_source ?? [] },
    });
  } else {
    saveScanSeen(key, through);
    useScanNotice.setState({ notice: null });
  }
  return report;
}

/** "The photo library cannot be reached", naming the source when there are several. */
function unavailableText(sourceId: number): string {
  const names = useNames.getState();
  const name = names.sourceCount > 1 ? sourceName(names.folders, sourceId) : undefined;
  return name ? t('scanSourceUnavailable', { name }) : t('scanLibraryUnavailable');
}

/** A scan.changed that is not `running`: ask for the report, and say so if a check this person started failed. */
export function onScanEnded(scan?: Scan): void {
  if (scan && scan.id === myScanId && scan.status !== 'running') {
    myScanId = null;
    if (scan.status === 'failed') toastError(scan.error === 'library_unavailable' ? unavailableText(scan.source_id) : t('scanFailed', { error: scan.error ?? '' }));
  }
  void checkScanReport();
}

/** Mark the scans up to `through` as reported (opened or dismissed). */
export function markScansSeen(through: number): void {
  if (scope !== null) saveScanSeen(scope, through);
  useScanNotice.setState({ notice: null });
}

/** Open the photos of scans `after` < ID <= `through` as a normal list. */
export function showScanPhotos(after: number, through: number, sourceId?: number): void {
  useBrowse.getState().applyView(scanFilter(after, through, sourceId), 'taken_desc');
}

/** The notice's "Show": open the list and remember the scans as reported. */
export function showNotice(n: ScanNotice, sourceId?: number): void {
  showScanPhotos(n.after, n.through, sourceId);
  markScansSeen(n.through);
}

/** "Check for new photos": any signed-in user. */
export async function startCheck(): Promise<void> {
  try {
    const started = await call(api.POST('/scans', { body: {} }));
    myScanId = started.id;
    toast(t('scanCheckStarted'));
  } catch (e) {
    if (e instanceof ApiError && e.code === 'already_running') {
      toast(t('scanAlreadyUnderway'));
      void checkScanReport(); // brings the running scan's progress
    } else toastError(errorMessage(e));
  }
}
