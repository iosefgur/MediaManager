-- claim_jobs never leases more than p_limit jobs (fix approved by the user on 2026-12-25).
--
-- Until now its last statement was "UPDATE jobs ... WHERE id IN (SELECT ... LIMIT p_limit FOR UPDATE
-- SKIP LOCKED)". PostgreSQL plans that IN as a semi-join, and depending on the plan it may run the
-- subquery more than once (a rescan for each outer row, or again in a recheck). With SKIP LOCKED each
-- run can lock and return other rows while other sessions claim at the same time, so one call could
-- lease several jobs for a limit of 1 (seen: the NAS runner's playback lane got 3 conversions at once).
--
-- The ids are now chosen in "id = ANY (ARRAY(SELECT ...))". An uncorrelated ARRAY sub-select is always
-- an initplan: it runs once per statement, before the UPDATE reads any row, and its result is reused by
-- every scan and recheck of that statement. So exactly the rows it locked are leased, at most p_limit.
-- A CTE would also work only when materialized, and its join could still be planned with rescans of
-- the CTE scan; the array form has no join at all and scans jobs by its primary key.
--
-- The lease expiry step uses the same form. Running its subquery twice was harmless (every expired job
-- may be requeued), but one shape for both steps is easier to check. Everything else is unchanged: the
-- signature, expiry first, one job type per claim chosen by the top job's priority, the order
-- (priority DESC, id), and SKIP LOCKED.

CREATE OR REPLACE FUNCTION claim_jobs(p_executor text, p_job_types text[], p_limit integer, p_worker_id bigint DEFAULT NULL)
RETURNS SETOF jobs LANGUAGE plpgsql AS $$
DECLARE v_type text; v_lease interval;
BEGIN
  UPDATE jobs SET
    status           = CASE WHEN attempts < max_attempts OR rerun THEN 'queued' ELSE 'failed' END,
    finished_at      = CASE WHEN attempts < max_attempts OR rerun THEN NULL ELSE now() END,
    attempts         = CASE WHEN rerun THEN 0 ELSE attempts END,
    rerun            = false,
    lease_token      = NULL,
    lease_expires_at = NULL,
    error_code       = 'lease_expired',
    error_message    = 'the job runner stopped responding'
  WHERE id = ANY (ARRAY(
    SELECT x.id FROM jobs x WHERE x.status = 'running' AND x.lease_expires_at < now() FOR UPDATE SKIP LOCKED));

  SELECT t.job_type, make_interval(secs => t.lease_seconds) INTO v_type, v_lease
  FROM job_types t CROSS JOIN LATERAL (
    SELECT j.priority, j.id FROM jobs j
    WHERE j.job_type = t.job_type AND j.status = 'queued' AND j.run_after <= now()
    ORDER BY j.priority DESC, j.id LIMIT 1) top
  WHERE t.executor = p_executor AND t.job_type = ANY (p_job_types)
  ORDER BY top.priority DESC, top.id LIMIT 1;

  RETURN QUERY
  UPDATE jobs SET
    status = 'running', attempts = attempts + 1, rerun = false,
    lease_token = gen_random_uuid(), lease_expires_at = now() + v_lease,
    worker_id = p_worker_id, started_at = now(), progress = NULL, error_code = NULL, error_message = NULL
  WHERE id = ANY (ARRAY(
    SELECT j.id FROM jobs j
    WHERE j.job_type = v_type AND j.status = 'queued' AND j.run_after <= now()
    ORDER BY j.priority DESC, j.id LIMIT p_limit FOR UPDATE SKIP LOCKED))
  RETURNING *;
END $$;
