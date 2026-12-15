import { t } from '../i18n/strings';

const LOCALE = 'en';

/** Parse the date and time parts of a LocalDateTime without involving a time zone. */
function parts(local: string): { y: number; m: number; d: number; hh: number; mm: number; ss: number } | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}):(\d{2}))?/.exec(local);
  if (!m) return null;
  return { y: +m[1]!, m: +m[2]!, d: +m[3]!, hh: +(m[4] ?? 0), mm: +(m[5] ?? 0), ss: +(m[6] ?? 0) };
}

export function formatDay(day: string): string {
  if (day === 'undated') return t('undatedGroup');
  const p = parts(day);
  if (!p) return day;
  return new Intl.DateTimeFormat(LOCALE, { dateStyle: 'full', timeZone: 'UTC' }).format(Date.UTC(p.y, p.m - 1, p.d));
}

export function formatMonth(period: string): string {
  const p = parts(`${period}-01`);
  if (!p) return period;
  return new Intl.DateTimeFormat(LOCALE, { month: 'long', timeZone: 'UTC' }).format(Date.UTC(p.y, p.m - 1, 1));
}

/** Show only as much of the date as is known. */
export function formatTaken(local: string | null, precision: string | null): string {
  if (!local) return t('infoDateUnknown');
  const p = parts(local);
  if (!p) return local;
  const at = Date.UTC(p.y, p.m - 1, p.d, p.hh, p.mm, p.ss);
  const opts: Intl.DateTimeFormatOptions =
    precision === 'year'
      ? { year: 'numeric' }
      : precision === 'month'
        ? { year: 'numeric', month: 'long' }
        : precision === 'day'
          ? { dateStyle: 'long' }
          : precision === 'minute'
            ? { dateStyle: 'long', timeStyle: 'short' }
            : { dateStyle: 'long', timeStyle: 'medium' };
  return new Intl.DateTimeFormat(LOCALE, { ...opts, timeZone: 'UTC' }).format(at);
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

export function formatNumber(n: number): string {
  return new Intl.NumberFormat(LOCALE).format(n);
}

export function baseName(path: string): string {
  const cut = Math.max(path.lastIndexOf('/'), path.lastIndexOf('\\'));
  return cut >= 0 ? path.slice(cut + 1) : path;
}

/** "June 2009" for a year and a month number (1-12). */
export function formatMonthYear(y: number, m: number): string {
  return new Intl.DateTimeFormat(LOCALE, { month: 'long', year: 'numeric', timeZone: 'UTC' }).format(Date.UTC(y, m - 1, 1));
}

/** "Jun" for a period like "2019-06". */
export function formatMonthShort(period: string): string {
  const p = parts(`${period}-01`);
  if (!p) return period;
  return new Intl.DateTimeFormat(LOCALE, { month: 'short', timeZone: 'UTC' }).format(Date.UTC(p.y, p.m - 1, 1));
}
