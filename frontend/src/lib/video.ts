/** Helpers for videos: tile text, kind of a list, and the player link. Nothing here touches the network. */
import type { AssetFilter, AssetSummary } from '../api/types';
import { t } from '../i18n/strings';

export type MediaKind = NonNullable<AssetFilter['media_kind']>;
export const MEDIA_KINDS: MediaKind[] = ['image', 'all', 'video'];

/** An unknown type counts as an image (the contract says to show it like one). */
export const isVideo = (a: Pick<AssetSummary, 'asset_type'> | null | undefined): boolean => a?.asset_type === 'video';

/**
 * A video listed for people (a person filter or a name search) is a guess when one of those people is
 * only probable in it (`probable_person_ids`); a photo never is.
 */
export function isGuess(a: Pick<AssetSummary, 'asset_type' | 'probable_person_ids'>, personIds: readonly number[]): boolean {
  if (!isVideo(a) || personIds.length === 0) return false;
  const probable = a.probable_person_ids ?? [];
  return probable.some((id) => personIds.includes(id));
}

/** "0:42", "12:05", "1:02:03". Null for a missing or non-positive duration. */
export function formatDuration(ms: number | null | undefined): string | null {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms <= 0) return null;
  const total = Math.max(1, Math.round(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const two = (n: number) => String(n).padStart(2, '0');
  return h > 0 ? `${h}:${two(m)}:${two(s)}` : `${m}:${two(s)}`;
}

/** A moment in a video: "0:00", "0:42", "1:02:03" (whole seconds, rounded down). */
export function formatMoment(ms: number): string {
  const total = Math.max(0, Math.floor((Number.isFinite(ms) ? ms : 0) / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const two = (n: number) => String(n).padStart(2, '0');
  return h > 0 ? `${h}:${two(m)}:${two(total % 60)}` : `${m}:${two(total % 60)}`;
}

/** The filter's media kind, `all` when none is set. */
export const mediaKindOf = (filter: AssetFilter): MediaKind => filter.media_kind ?? 'all';

/** The same filter with another kind; `all` is the default and is not stored. */
export function withMediaKind(filter: AssetFilter, kind: MediaKind): AssetFilter {
  const { media_kind: _old, ...rest } = filter;
  void _old;
  return kind === 'all' ? rest : { ...rest, media_kind: kind };
}

/** Valid link path from `createStreamLink`; the file name part may not hold a slash. */
export const STREAM_PATH = /^\/api\/v1\/stream\/[A-Za-z0-9_-]{43}\/[^/]+$/;
export const isStreamPath = (p: string): boolean => STREAM_PATH.test(p);

/** For screen readers and tooltips: "Video, 0:42". */
export function videoWord(a: Pick<AssetSummary, 'duration_ms'>): string {
  const d = formatDuration(a.duration_ms);
  return d ? t('videoTile', { duration: d }) : t('videoTileNoLength');
}
