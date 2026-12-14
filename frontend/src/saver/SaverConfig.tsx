import { useEffect, useState } from 'react';

import { api, call } from '../api/client';
import type { SetInfo } from '../api/types';
import { t } from '../i18n/strings';
import { defaultSaverSettings, saverExit, saverSettingsGet, saverSettingsSet, type SaverSettings } from '../platform/screensaver';
import { connectForSaver } from './connect';

const INTERVALS = [3, 5, 10, 20, 30, 60];

/** `/c`: a small window to choose the set, the time per photo and the order. */
export function SaverConfig() {
  const [settings, setSettings] = useState<SaverSettings>(defaultSaverSettings);
  const [sets, setSets] = useState<SetInfo[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let alive = true;
    void (async () => {
      const stored = await saverSettingsGet().catch(() => null);
      if (!alive) return;
      if (stored) setSettings(stored);
      try {
        if ((await connectForSaver(stored?.server ?? '')) !== 'ok') throw new Error('offline');
        const list = (await call(api.GET('/sets'))).items;
        if (alive) setSets(list);
      } catch {
        if (alive) setFailed(true);
      }
    })();
    return () => {
      alive = false;
    };
  }, []);

  const options = [...(sets ?? [])];
  if (settings.set_id !== null && !options.some((s) => s.id === settings.set_id)) {
    options.unshift({ id: settings.set_id, name: settings.set_name } as unknown as SetInfo);
  }
  const patch = (p: Partial<SaverSettings>) => setSettings((s) => ({ ...s, ...p }));

  async function save() {
    await saverSettingsSet(settings).catch(() => undefined);
    await saverExit().catch(() => undefined);
  }

  return (
    <form
      className="stack saver-config"
      data-testid="saver-config"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      <h1>{t('saverSettingsTitle')}</h1>
      {failed && (
        <p className="hint" role="status">
          {t('saverSetsFailed')}
        </p>
      )}
      <label>
        {t('saverSet')}
        <select
          data-testid="saver-set"
          value={settings.set_id ?? ''}
          onChange={(e) => {
            const id = Number(e.target.value);
            patch({ set_id: id, set_name: options.find((s) => s.id === id)?.name ?? '' });
          }}
        >
          {settings.set_id === null && <option value="">{t('none')}</option>}
          {options.map((s) => (
            <option key={s.id} value={s.id}>
              {s.name}
            </option>
          ))}
        </select>
      </label>
      <label>
        {t('slideshowInterval')}
        <select data-testid="saver-interval" value={settings.interval_sec} onChange={(e) => patch({ interval_sec: Number(e.target.value) })}>
          {[...new Set([...INTERVALS, settings.interval_sec])].sort((a, b) => a - b).map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </label>
      <label className="check">
        <input type="checkbox" data-testid="saver-shuffle" checked={settings.shuffle} onChange={(e) => patch({ shuffle: e.target.checked })} />
        {t('slideshowOrderShuffle')}
      </label>
      <label className="check">
        <input type="checkbox" data-testid="saver-all-monitors" checked={settings.all_monitors} onChange={(e) => patch({ all_monitors: e.target.checked })} />
        {t('saverAllMonitors')}
      </label>
      <div className="row end">
        <button type="button" onClick={() => void saverExit()}>
          {t('cancel')}
        </button>
        <button type="submit" className="primary" data-testid="saver-save">
          {t('save')}
        </button>
      </div>
    </form>
  );
}
