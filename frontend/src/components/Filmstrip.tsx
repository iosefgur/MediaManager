import { useEffect, useRef } from 'react';

import type { AssetSummary } from '../api/types';
import { t } from '../i18n/strings';
import { Thumb } from './Thumb';

const REACH = 25;

/** A row of small pictures around the current photo. Only those near it are drawn. */
export function Filmstrip({ items, index, onGo }: { items: AssetSummary[]; index: number; onGo: (i: number) => void }) {
  const current = useRef<HTMLButtonElement>(null);
  const from = Math.max(0, index - REACH);
  const to = Math.min(items.length, index + REACH + 1);

  useEffect(() => {
    current.current?.scrollIntoView({ inline: 'center', block: 'nearest' });
  }, [index]);

  return (
    <div className="filmstrip" data-testid="filmstrip" role="group" aria-label={t('filmstrip')}>
      {items.slice(from, to).map((a, k) => {
        const i = from + k;
        return (
          <button
            key={a.id}
            ref={i === index ? current : undefined}
            type="button"
            className={`film-item${i === index ? ' current' : ''}`}
            aria-current={i === index ? 'true' : undefined}
            aria-label={t('viewerPosition', { index: i + 1, total: items.length })}
            tabIndex={-1}
            onClick={() => onGo(i)}
          >
            <Thumb asset={a} />
          </button>
        );
      })}
    </div>
  );
}
