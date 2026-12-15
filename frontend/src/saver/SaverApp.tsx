import { useCallback, useEffect, useState } from 'react';

import type { AssetSummary } from '../api/types';
import { SlidePlayer } from '../components/Slideshow';
import { t } from '../i18n/strings';
import { saverExit, saverSettingsGet, type SaverSettings } from '../platform/screensaver';
import { ClockScreen } from './ClockScreen';
import { connectForSaver, loadSetPhotos } from './connect';
import { useExitOnInput } from './useExitOnInput';

type State =
  | { kind: 'loading' }
  | { kind: 'message'; text: string }
  | { kind: 'play'; items: AssetSummary[]; settings: SaverSettings };

const RETRY_MS = 60_000;

/** `/s`: the screensaver itself. Never shows an error dialog and never asks for a password. */
export function SaverApp() {
  const [state, setState] = useState<State>({ kind: 'loading' });
  const exit = useCallback(() => void saverExit().catch(() => undefined), []);
  useExitOnInput(exit);

  useEffect(() => {
    document.body.classList.add('saver');
    return () => document.body.classList.remove('saver');
  }, []);

  useEffect(() => {
    let alive = true;
    let retry: ReturnType<typeof setTimeout> | undefined;
    async function run() {
      let next: State;
      try {
        const settings = await saverSettingsGet();
        if (!settings || settings.set_id === null) next = { kind: 'message', text: t('saverNoSettings') };
        else {
          const result = await connectForSaver(settings.server);
          if (result === 'no_token' || result === 'unauthorized' || result === 'no_server') next = { kind: 'message', text: t('saverNotSignedIn') };
          else if (result === 'unreachable') next = { kind: 'message', text: t('saverUnreachable') };
          else {
            const items = await loadSetPhotos(settings.set_id);
            next = items.length === 0 ? { kind: 'message', text: t('slideshowEmpty') } : { kind: 'play', items, settings };
          }
        }
      } catch {
        next = { kind: 'message', text: t('saverUnreachable') };
      }
      if (!alive) return;
      setState(next);
      // A server that was off at start may come back; look again every minute.
      if (next.kind === 'message') retry = setTimeout(() => void run(), RETRY_MS);
    }
    void run();
    return () => {
      alive = false;
      clearTimeout(retry);
    };
  }, []);

  if (state.kind === 'play') {
    return (
      <SlidePlayer
        items={state.items}
        controls={false}
        emptyText={t('slideshowEmpty')}
        settings={{ intervalSec: state.settings.interval_sec, shuffle: state.settings.shuffle, loop: true, transition: 'crossfade', speed: 'normal', caption: false }}
      />
    );
  }
  return <ClockScreen message={state.kind === 'message' ? state.text : undefined} />;
}
