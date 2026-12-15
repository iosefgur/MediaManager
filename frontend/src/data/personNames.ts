import { useEffect, useState } from 'react';

import { api, call } from '../api/client';
import { t } from '../i18n/strings';

/** Names of the people that filters refer to. The People panel fills it as it loads; missing ones are fetched once. */
export const personNames = new Map<number, string>();

export function usePersonNames(ids: number[]): (id: number) => string {
  const [, bump] = useState(0);
  const key = ids.join(',');
  useEffect(() => {
    if (ids.every((id) => personNames.has(id))) return;
    let alive = true;
    call(api.GET('/people'))
      .then((r) => {
        r.items.forEach((p) => personNames.set(p.id, p.name));
        if (alive) bump((n) => n + 1);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
    // `key` stands for the ids.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return (id) => personNames.get(id) ?? t('personFilterFallback');
}
