import { memo, useEffect, useState } from 'react';

import type { AssetSummary } from '../api/types';
import { thumbs } from '../data/images';
import { t } from '../i18n/strings';
import type { ThumbResult } from '../lib/thumbs';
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

export const Thumb = memo(function Thumb({ asset }: { asset: AssetSummary }) {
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

  if (result?.state === 'ready') {
    return <img className="thumb-img" src={result.url} alt="" draggable={false} />;
  }
  const text = placeholderText(result);
  return (
    <div className={`thumb-ph ${result?.state ?? 'loading'}`} aria-hidden={text ? undefined : true}>
      {text && <span dir="auto">{text}</span>}
    </div>
  );
});
