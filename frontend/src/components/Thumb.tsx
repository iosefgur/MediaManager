import { memo, useEffect, useState } from 'react';

import type { AssetSummary } from '../api/types';
import { thumbs } from '../data/images';
import { t } from '../i18n/strings';
import type { ThumbResult } from '../lib/thumbs';
import { formatDuration, isVideo } from '../lib/video';
import { useLive } from '../state/events';

/** Why a photo has no picture to show. */
function placeholderText(result: ThumbResult | null): string | null {
  switch (result?.state) {
    case 'not_ready':
      return t('previewNotReady');
    case 'unreadable':
      return t('unreadable');
    case 'missing':
      return t('fileMissing');
    case 'error':
      return t('imageLoadFailed');
    default:
      return null;
  }
}

export const Thumb = memo(function Thumb({ asset, guess = false }: { asset: AssetSummary; guess?: boolean }) {
  const [result, setResult] = useState<ThumbResult | null>(null);
  // A preview that was missing may have been made since.
  const changedAt = useLive((s) => s.changed[asset.id]?.at);
  const { id, edit_version: version, previews_ready: ready, read_error: readError } = asset;

  useEffect(() => {
    if (readError) {
      setResult({ state: 'unreadable' });
      return;
    }
    if (!ready) {
      setResult({ state: 'not_ready' });
      return;
    }
    const hit = thumbs.cached(id, version);
    setResult(hit ? { state: 'ready', url: hit } : null);
    return thumbs.request(id, version, setResult);
  }, [id, version, ready, readError, changedAt]);

  const video = isVideo(asset);
  const length = video ? formatDuration(asset.duration_ms) : null;
  // A play mark and the length on a video's picture; the picture itself is a poster frame.
  const mark = video ? (
    <span className="video-mark" data-testid="video-mark" aria-hidden="true">
      {!readError && <span className="video-play" data-play="1" data-testid="video-play-button" role="button" aria-label={t('videoPlayTile', { duration: length ?? '' }).trim()}>▶</span>}
      {length && <span className="video-length" dir="ltr" data-testid="video-length">{length}</span>}
    </span>
  ) : null;

  // Listed for a person who is only probably in this video: a small "?" in the corner, apart from the play button.
  const guessMark = guess ? (
    <span className="guess-mark" data-testid="guess-mark" title={t('guessTile')} role="img" aria-label={t('guessTile')}>
      ?
    </span>
  ) : null;

  if (result?.state === 'ready') {
    return (
      <>
        <img className="thumb-img" src={result.url} alt="" draggable={false} />
        {mark}
        {guessMark}
      </>
    );
  }
  const text = placeholderText(result);
  return (
    <>
      <div className={`thumb-ph ${result?.state ?? 'loading'}`} aria-hidden={text ? undefined : true}>
        {text && <span dir="auto">{text}</span>}
      </div>
      {mark}
      {guessMark}
    </>
  );
});
