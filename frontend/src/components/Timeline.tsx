import { useEffect, useMemo, useState } from 'react';

import { api, call } from '../api/client';
import { isAbort } from '../api/errors';
import { t } from '../i18n/strings';
import { filterKey, monthRange, normalizeFilter } from '../lib/filter';
import { formatMonth, formatNumber } from '../lib/format';
import { useBrowse } from '../state/browse';
import { useLive } from '../state/events';

interface Bucket {
  period: string;
  count: number;
}

/** Years and months with photo counts; choosing one narrows the dates of the grid. */
export function Timeline() {
  const filter = useBrowse((s) => s.filter);
  const patchFilter = useBrowse((s) => s.patchFilter);
  const epoch = useLive((s) => s.epoch);
  const [buckets, setBuckets] = useState<Bucket[]>([]);
  const [undated, setUndated] = useState(0);
  const [open, setOpen] = useState<Set<string>>(new Set());

  // The timeline shows every date, even while the grid is narrowed to one month.
  const base = useMemo(() => {
    const f = { ...filter };
    delete f.taken_from;
    delete f.taken_to;
    delete f.undated;
    return normalizeFilter(f);
  }, [filter]);
  const key = filterKey(base);

  useEffect(() => {
    const controller = new AbortController();
    call(api.POST('/assets/timeline', { body: { filter: base, group_by: 'month' }, signal: controller.signal }))
      .then((r) => {
        setBuckets(r.buckets.map((b) => ({ period: b.period, count: b.count })));
        setUndated(r.undated_count);
      })
      .catch((e) => {
        if (!isAbort(e)) setBuckets([]);
      });
    return () => controller.abort();
    // `base` is represented by `key`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, epoch]);

  const years = useMemo(() => {
    const map = new Map<string, { count: number; months: Bucket[] }>();
    for (const b of buckets) {
      const y = b.period.slice(0, 4);
      const entry = map.get(y) ?? { count: 0, months: [] };
      entry.count += b.count;
      entry.months.push(b);
      map.set(y, entry);
    }
    return [...map.entries()];
  }, [buckets]);

  function toggle(year: string) {
    const next = new Set(open);
    if (!next.delete(year)) next.add(year);
    setOpen(next);
  }

  const current = filter.taken_from?.slice(0, 7);
  return (
    <div className="timeline">
      {years.length === 0 && undated === 0 && <p className="hint">{t('timelineEmpty')}</p>}
      <ul>
        {years.map(([year, info]) => (
          <li key={year}>
            <div className="tl-year">
              <button type="button" className="tree-toggle" aria-expanded={open.has(year)} aria-label={`${year}`} onClick={() => toggle(year)}>
                <span aria-hidden="true" className={open.has(year) ? 'chev open' : 'chev'} />
              </button>
              <button
                type="button"
                className={`tl-name${filter.taken_from === `${year}-01-01` && filter.taken_to === `${year}-12-31` ? ' current' : ''}`}
                onClick={() => patchFilter({ taken_from: `${year}-01-01`, taken_to: `${year}-12-31`, undated: false })}
              >
                <span>{year}</span>
                <span className="count">{formatNumber(info.count)}</span>
              </button>
            </div>
            {open.has(year) && (
              <ul className="tl-months">
                {info.months.map((m) => (
                  <li key={m.period}>
                    <button
                      type="button"
                      className={`tl-name${current === m.period ? ' current' : ''}`}
                      onClick={() => patchFilter({ ...monthRange(m.period), undated: false })}
                    >
                      <span>{formatMonth(m.period)}</span>
                      <span className="count">{formatNumber(m.count)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </li>
        ))}
      </ul>
      {undated > 0 && (
        <button type="button" className="tl-name undated" onClick={() => patchFilter({ undated: true, taken_from: undefined, taken_to: undefined })}>
          {t('undatedCount', { count: formatNumber(undated) })}
        </button>
      )}
    </div>
  );
}
