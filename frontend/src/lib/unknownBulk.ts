import type { Face } from '../api/types';
import { t } from '../i18n/strings';
import { facesText } from './groupBulk';
import type { FaceBulkResult } from './suggestBulk';
import { iso } from './peopleText';

/** An unknown face as it was seen when ticked: the run sends exactly this revision. */
export interface UnknownPick {
  faceId: number;
  revision: number;
}

export type UnknownAction = 'clear' | 'confirm';

/** Only a face marked as an unknown person can be ticked (not a face marked "not a face"). */
export function pickOfUnknown(f: Face): UnknownPick | null {
  return f.person_status === 'ignored' ? { faceId: f.id, revision: f.revision } : null;
}

/** The faces between two faces of the list (both ends included), in list order. */
export function pickUnknownRange(faces: readonly Face[], fromId: number, toId: number): UnknownPick[] {
  const a = faces.findIndex((f) => f.id === fromId);
  const b = faces.findIndex((f) => f.id === toId);
  if (b < 0) return [];
  const [lo, hi] = a < 0 ? [b, b] : [Math.min(a, b), Math.max(a, b)];
  return faces.slice(lo, hi + 1).flatMap((f) => pickOfUnknown(f) ?? []);
}

const STOP_TEXT = {
  user: 'groupsStoppedUser',
  offline: 'groupsStoppedOffline',
  busy: 'groupsStoppedBusy',
  signed_out: 'groupsStoppedSignedOut',
  errors: 'groupsStoppedErrors',
} as const;

/** The one message at the end of a run. */
export function unknownBulkText(action: UnknownAction, personName: string | null, r: FaceBulkResult): string {
  const parts: string[] = [];
  parts.push(action === 'clear' ? t('unknownResultBack', { faces: facesText(r.applied) }) : t('unknownResultNamed', { faces: facesText(r.applied), name: iso(personName ?? '') }));
  if (r.stale > 0) parts.push(t('sugResultStale', { faces: facesText(r.stale) }));
  if (r.merged > 0) parts.push(t('sugResultMerged', { faces: facesText(r.merged) }));
  if (r.missing > 0) parts.push(t('sugResultMissing', { faces: facesText(r.missing) }));
  if (r.stopped) parts.push(t(STOP_TEXT[r.stopped]));
  if (r.notRun.length > 0) parts.push(t('sugResultNotRun', { faces: facesText(r.notRun.length) }));
  return parts.join(' ');
}
