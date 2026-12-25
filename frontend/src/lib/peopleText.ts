import { t } from '../i18n/strings';

/**
 * A name put into a sentence keeps its own direction: a Hebrew name in an English line (or the other
 * way round) is not reordered by its neighbours. FSI ... PDI draw nothing.
 */
export function iso(name: string): string {
  return `\u2068${name}\u2069`;
}

/** A name for comparing: trimmed, inner spaces collapsed, composed form, case folded (also for Hebrew text). */
export function nameKey(name: string): string {
  return name.normalize('NFC').replace(/[\u2068\u2069]/g, '').trim().replace(/\s+/g, ' ').toLowerCase();
}

/** Text without the isolating marks, for comparing in tests and for copying. */
export function plain(text: string): string {
  return text.replace(/[\u2068\u2069]/g, '');
}

/** How many names a title or message lists before it says "and N more". */
export const NAMES_SHOWN = 3;

/**
 * Names for a title or a message: "Anna", "Anna and Ben", "Anna, Ben and Carl", and with more than
 * `shown` names "Anna, Ben, Carl and 2 more". The full list belongs in a tooltip.
 */
export function joinNames(names: string[], shown = NAMES_SHOWN): string {
  names = names.map(iso);
  if (names.length <= 1) return names[0] ?? '';
  if (names.length <= shown) return t('namesAnd', { list: names.slice(0, -1).join(t('namesSep')), last: names[names.length - 1]! });
  return t('namesAndMore', { list: names.slice(0, shown).join(t('namesSep')), count: names.length - shown });
}

/** Every name, for a tooltip or a screen reader. */
export function allNames(names: string[]): string {
  return joinNames(names, names.length);
}

/** The query for the other words of a search once one name is fixed by a person (see SearchPerson). */
export function remainingQuery(people: { text: string }[], picked: number, otherWords: string): string {
  const parts = people.filter((_, i) => i !== picked).map((p) => p.text);
  if (otherWords.trim()) parts.push(otherWords.trim());
  return parts.join(', ');
}
