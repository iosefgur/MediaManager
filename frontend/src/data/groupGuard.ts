import { useEffect, useRef } from 'react';

import { ApiError } from '../api/errors';
import { isDeciding } from '../state/faceGroups';
import { useBrowse } from '../state/browse';
import { useLive } from '../state/events';

/**
 * While a group of unnamed faces is shown: groups are replaced at each regrouping, so a 404 for it or
 * the `face_clusters.changed` event drops the group filter (one message). Returns true when `error`
 * is that 404, so the caller can hide its error box.
 */
export function useGroupGuard(error: unknown): boolean {
  const groupId = useBrowse((s) => s.filter.face_cluster_id);
  const replaced = useLive((s) => s.groupsReplaced);
  const seen = useRef(replaced);
  useEffect(() => {
    if (replaced === seen.current) return;
    seen.current = replaced;
    const st = useBrowse.getState();
    // The group of the selection offered for a search is replaced too.
    const g = st.filter.face_cluster_id ?? st.before?.filter.face_cluster_id;
    if (g !== undefined && !isDeciding(g)) useBrowse.getState().dropGroup(true);
  }, [replaced]);
  const gone = groupId !== undefined && error instanceof ApiError && error.status === 404;
  useEffect(() => {
    if (gone && !isDeciding(groupId)) useBrowse.getState().dropGroup(true);
  }, [gone, groupId]);
  return gone;
}
