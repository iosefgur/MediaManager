import { useEffect, useMemo, useRef, useState } from 'react';

import type { AssetSort } from '../api/types';
import type { TimelineData } from '../data/timeline';
import { t } from '../i18n/strings';
import { buildStrip, currentOf, labelStep, monthsFit } from '../lib/dateStrip';
import { formatMonth, formatMonthShort, formatNumber } from '../lib/format';
import { useTopDay } from '../state/topDay';
import { useNarrow } from '../state/ui';

export type StripTarget = { period: string } | { undated: true };

interface Props {
  data: TimelineData;
  sort: AssetSort;
  onJump: (target: StripTarget) => void;
}

const UNDATED = 'undated';
const HOVER_MS = 250;

/**
 * A strip of years next to the grid's scroll bar, for date-sorted lists. It shows where the view is and
 * jumps to a year or month without filtering. Months show for the year under the pointer or the focus, or
 * for every year when there is room. One tab stop; the arrow keys move inside.
 */
export function DateStrip({ data, sort, onJump }: Props) {
  // The day at the top of the grid (or "undated"); read here so scrolling does not re-render the library.
  const topDay = useTopDay((s) => s.day);
  const years = useMemo(() => buildStrip(data.buckets, sort), [data.buckets, sort]);
  const compact = useNarrow(700);
  const box = useRef<HTMLDivElement>(null);
  const [height, setHeight] = useState(400);
  const [hover, setHover] = useState<string | null>(null);
  const hoverTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const [focusKey, setFocusKey] = useState<string | null>(null);
  const [active, setActive] = useState<string | null>(null);
  const stops = useRef(new Map<string, HTMLButtonElement>());

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const read = () => setHeight(el.clientHeight);
    read();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(read);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  useEffect(() => () => clearTimeout(hoverTimer.current), []);

  const here = currentOf(topDay);
  const n = years.length + (data.undated > 0 ? 1 : 0);
  const step = labelStep(height, n);
  const roomy = monthsFit(height, n);
  const open = focusKey ?? hover;
  const tabStop = active ?? (here.year ?? years[0]?.year ?? (data.undated > 0 ? UNDATED : null));

  if (n === 0) return null;

  function focusStop(key: string | undefined) {
    if (!key) return;
    setActive(key);
    stops.current.get(key)?.focus();
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    const key = (e.target as HTMLElement).dataset['stop'];
    if (!key) return;
    const yearKeys = [...years.map((y) => y.year), ...(data.undated > 0 ? [UNDATED] : [])];
    const isMonth = key.includes('-');
    const yearOf = key.slice(0, 4);
    const rtl = getComputedStyle(e.currentTarget).direction === 'rtl';
    const into = rtl ? 'ArrowLeft' : 'ArrowRight';
    const out = rtl ? 'ArrowRight' : 'ArrowLeft';
    if (!isMonth) {
      const i = yearKeys.indexOf(key);
      if (e.key === 'ArrowDown') focusStop(yearKeys[Math.min(yearKeys.length - 1, i + 1)]);
      else if (e.key === 'ArrowUp') focusStop(yearKeys[Math.max(0, i - 1)]);
      else if (e.key === 'Home') focusStop(yearKeys[0]);
      else if (e.key === 'End') focusStop(yearKeys[yearKeys.length - 1]);
      else if (e.key === into) {
        const first = years.find((y) => y.year === key)?.months[0];
        if (!first) return;
        // The months are drawn once the year is open; wait for that render before moving the focus.
        setFocusKey(key);
        requestAnimationFrame(() => focusStop(first.period));
      } else return;
    } else {
      const months = years.find((y) => y.year === yearOf)?.months ?? [];
      const i = months.findIndex((m) => m.period === key);
      if (e.key === 'ArrowDown') focusStop(months[Math.min(months.length - 1, i + 1)]?.period);
      else if (e.key === 'ArrowUp') focusStop(months[Math.max(0, i - 1)]?.period);
      else if (e.key === 'Home') focusStop(months[0]?.period);
      else if (e.key === 'End') focusStop(months[months.length - 1]?.period);
      else if (e.key === out || e.key === 'Escape') focusStop(yearOf);
      else return;
    }
    e.preventDefault();
    e.stopPropagation();
  }

  const reg = (key: string) => (el: HTMLButtonElement | null) => {
    if (el) stops.current.set(key, el);
    else stops.current.delete(key);
  };

  return (
    <div
      ref={box}
      className={`date-strip${compact ? ' compact' : ''}`}
      data-testid="date-strip"
      role="toolbar"
      aria-orientation="vertical"
      aria-label={t('dateStripLabel')}
      onKeyDown={onKeyDown}
      onFocus={(e) => {
        const key = (e.target as HTMLElement).dataset['stop'];
        if (key) {
          setActive(key);
          setFocusKey(key.slice(0, 4));
        }
      }}
      onBlur={(e) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setFocusKey(null);
      }}
    >
      {years.map((y, i) => {
        const showMonths = roomy || open === y.year;
        const isHere = here.year === y.year;
        return (
          <div
            key={y.year}
            className={`ds-year${showMonths ? ' open' : ''}${isHere ? ' here' : ''}`}
            data-testid="strip-year"
            onMouseEnter={() => {
              clearTimeout(hoverTimer.current);
              hoverTimer.current = setTimeout(() => setHover(y.year), HOVER_MS);
            }}
            onMouseLeave={() => {
              clearTimeout(hoverTimer.current);
              hoverTimer.current = setTimeout(() => setHover(null), HOVER_MS);
            }}
          >
            <button
              type="button"
              ref={reg(y.year)}
              data-stop={y.year}
              tabIndex={tabStop === y.year ? 0 : -1}
              className="ds-btn"
              aria-label={`${t('dateStripJump', { period: y.year })}, ${formatNumber(y.count)}`}
              aria-current={isHere && !here.month ? 'location' : isHere ? 'true' : undefined}
              title={`${y.year} (${formatNumber(y.count)})`}
              onClick={() => onJump({ period: y.year })}
            >
              <span aria-hidden="true">{i % step === 0 ? (compact ? `’${y.year.slice(2)}` : y.year) : '·'}</span>
            </button>
            {showMonths && (
              <div className="ds-months" role="group" aria-label={y.year}>
                {y.months.map((m) => (
                  <button
                    key={m.period}
                    type="button"
                    ref={reg(m.period)}
                    data-stop={m.period}
                    tabIndex={tabStop === m.period ? 0 : -1}
                    className={`ds-btn month${here.month === m.period ? ' here' : ''}`}
                    aria-label={`${t('dateStripJump', { period: `${formatMonth(m.period)} ${y.year}` })}, ${formatNumber(m.count)}`}
                    aria-current={here.month === m.period ? 'location' : undefined}
                    title={`${formatMonth(m.period)} ${y.year} (${formatNumber(m.count)})`}
                    onClick={() => onJump({ period: m.period })}
                  >
                    <span aria-hidden="true">{formatMonthShort(m.period)}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        );
      })}
      {data.undated > 0 && (
        <div className={`ds-year ds-undated${here.undated ? ' here' : ''}`}>
          <button
            type="button"
            ref={reg(UNDATED)}
            data-stop={UNDATED}
            tabIndex={tabStop === UNDATED ? 0 : -1}
            className="ds-btn"
            aria-label={`${t('dateStripUndated')}, ${formatNumber(data.undated)}`}
            aria-current={here.undated ? 'location' : undefined}
            title={`${t('undatedGroup')} (${formatNumber(data.undated)})`}
            onClick={() => onJump({ undated: true })}
          >
            <span aria-hidden="true">{compact ? '?' : t('undatedGroup')}</span>
          </button>
        </div>
      )}
    </div>
  );
}
