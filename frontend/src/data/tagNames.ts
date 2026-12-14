import { useEffect, useState } from 'react';

import { api, call } from '../api/client';

/** Names of the tags that filters refer to, looked up once and remembered. Saved views carry only IDs. */
export const tagNames = new Map<number, string>();

export function useTagNames(ids: number[]): (id: number) => string {
  const [, bump] = useState(0);
  const key = ids.join(',');
  useEffect(() => {
    const missing = ids.filter((id) => !tagNames.has(id));
    if (missing.length === 0) return;
    call(api.GET('/tags', { params: { query: { limit: 500 } } }))
      .then((r) => {
        r.items.forEach((x) => tagNames.set(x.id, x.name));
        bump((n) => n + 1);
      })
      .catch(() => undefined);
    // `key` stands for the ids.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return (id) => tagNames.get(id) ?? `#${id}`;
}
