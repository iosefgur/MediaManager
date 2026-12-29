import { useCallback, useEffect, useRef, useState } from 'react';

import { isAbort } from '../api/errors';
import { t } from '../i18n/strings';
import { playbackLink } from '../state/play';

export interface PlayerApi {
  /** Pause when playing, play when paused (the Space key). */
  toggle: () => void;
  pause: () => void;
  /** Go to a moment (in ms) and play. */
  seek: (ms: number) => void;
}

/** The poster with what to do when the copy for the app is not there (yet). */
export function PlaybackNotice({ state, onExternal }: { state: 'pending' | 'failed'; onExternal: () => void }) {
  return (
    <div className="playback-notice" data-testid="playback-notice" data-state={state} role="status">
      <span className="video-note" data-testid="playback-notice-text" dir="auto">
        {state === 'pending' ? t('videoGettingReady') : t('videoCannotPlayInApp')}
      </span>
      <button type="button" className="play-btn alt" data-testid="viewer-open-external" onClick={onExternal}>
        {t('videoOpenExternal')}
      </button>
    </div>
  );
}

/**
 * The video, played inside the app from a fresh `playback` link (see `platform/stream.ts`). Controls
 * are the browser's own. Leaving (unmounting) pauses it and clears `src`, so the shell stops
 * reading. An error while playing (a link that ended, or a gone file) makes one new link and
 * goes on at the same second; a second error, or a refused link, is reported to `onProblem`.
 */
export function VideoPlayer({ assetId, poster, apiRef, onProblem, startMs = 0 }: { assetId: number; poster: string | null; startMs?: number; apiRef: React.RefObject<PlayerApi | null>; onProblem: (e?: unknown) => void }) {
  const el = useRef<HTMLVideoElement>(null);
  const [src, setSrc] = useState<string | null>(null);
  const retried = useRef(false);
  const resumeAt = useRef(startMs / 1000);
  const problem = useRef(onProblem);
  problem.current = onProblem;

  const link = useCallback(
    (signal: { live: boolean }) => {
      playbackLink(assetId).then(
        (s) => signal.live && setSrc(s),
        (e) => {
          if (signal.live && !isAbort(e)) problem.current(e);
        },
      );
    },
    [assetId],
  );

  useEffect(() => {
    const signal = { live: true };
    link(signal);
    // The ref is already empty when the clean-up runs, so the element is kept here.
    const v = el.current;
    return () => {
      signal.live = false;
      if (v) {
        v.pause();
        v.removeAttribute('src');
        v.load();
      }
    };
  }, [link]);

  useEffect(() => {
    apiRef.current = {
      pause: () => el.current?.pause(),
      seek: (ms) => {
        const v = el.current;
        if (!v) return;
        v.currentTime = Math.max(0, ms / 1000);
        void v.play().catch(() => undefined);
      },
      toggle: () => {
        const v = el.current;
        if (!v || !v.src) return;
        if (v.paused) void v.play().catch(() => undefined);
        else v.pause();
      },
    };
    return () => {
      apiRef.current = null;
    };
  }, [apiRef]);

  function onError() {
    const v = el.current;
    if (!v || !v.getAttribute('src')) return;
    if (retried.current) {
      problem.current();
      return;
    }
    retried.current = true;
    resumeAt.current = v.currentTime || 0;
    setSrc(null);
    link({ live: true });
  }

  return (
    // Family videos have no caption files.
    // eslint-disable-next-line jsx-a11y/media-has-caption
    <video
      ref={el}
      className="viewer-video"
      data-testid="viewer-video-player"
      aria-label={t('videoPlayerAria')}
      src={src ?? undefined}
      poster={poster ?? undefined}
      controls
      autoPlay
      playsInline
      preload="auto"
      onError={onError}
      onLoadedMetadata={() => {
        const v = el.current;
        if (v && resumeAt.current > 0) {
          v.currentTime = resumeAt.current;
          resumeAt.current = 0;
        }
      }}
    />
  );
}
