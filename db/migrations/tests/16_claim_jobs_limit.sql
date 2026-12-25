\ir helpers.sql
-- claim_jobs never leases more than p_limit jobs (0019), and otherwise claims as before.
BEGIN;
-- Push the planner to the plan that broke the old "id IN (SELECT ... LIMIT ... SKIP LOCKED)": a
-- generic plan with a nested-loop semi-join that runs the subquery again for every row of jobs. Under
-- these settings the 0003 version leased all five queued jobs for a limit of 1. The claims below must
-- hold whatever the plan. This session has not called claim_jobs yet, so its plans are made here.
SET LOCAL plan_cache_mode = force_generic_plan;
SET LOCAL enable_hashjoin = off;
SET LOCAL enable_mergejoin = off;
SET LOCAL enable_material = off;
SET LOCAL enable_hashagg = off;
SET LOCAL enable_sort = off;
DO $$
DECLARE ids bigint[]; got bigint[]; old jobs; n integer;
BEGIN
  -- Five queued scans (one type, equal priority) and an embedding for the worker.
  SELECT array_agg(enqueue_job('scan_library', 'synthetic:' || i) ORDER BY i) INTO ids FROM generate_series(1, 5) i;
  PERFORM enqueue_job('embed_text', 'synthetic query');

  -- ---- Limit 1 with several jobs queued: exactly one row, the first in (priority DESC, id) order
  SELECT array_agg(id ORDER BY id) INTO got FROM claim_jobs('nas', '{scan_library}', 1);
  PERFORM pg_temp.ok(got = ids[1:1], 'limit 1 claims exactly one job, the first');
  PERFORM pg_temp.ok((SELECT count(*) FROM jobs WHERE status = 'running') = 1, 'and leases only that one');

  -- ---- Limit 2: the next two; then more than are left: only what is left
  SELECT array_agg(id ORDER BY id) INTO got FROM claim_jobs('nas', '{scan_library}', 2);
  PERFORM pg_temp.ok(got = ids[2:3], 'limit 2 claims the next two');
  SELECT array_agg(id ORDER BY id) INTO got FROM claim_jobs('nas', '{scan_library}', 10);
  PERFORM pg_temp.ok(got = ids[4:5], 'a larger limit claims what is left');
  PERFORM pg_temp.ok((SELECT count(*) FROM jobs WHERE job_type = 'scan_library' AND status = 'running' AND attempts = 1) = 5,
    'each scan was leased once');
  SELECT count(*) INTO n FROM claim_jobs('nas', '{scan_library}', 1);
  PERFORM pg_temp.ok(n = 0, 'nothing left to claim');
  PERFORM pg_temp.ok((SELECT status = 'queued' FROM jobs WHERE job_type = 'embed_text'), 'the worker''s job is untouched');

  -- ---- Higher priority first, ties by id
  UPDATE jobs SET status = 'done', lease_token = NULL, lease_expires_at = NULL, finished_at = now()
  WHERE job_type = 'scan_library';
  SELECT array_agg(enqueue_job('scan_library', 'again:' || i) ORDER BY i) INTO ids FROM generate_series(1, 3) i;
  UPDATE jobs SET priority = 99 WHERE id = ids[3];
  SELECT array_agg(id) INTO got FROM claim_jobs('nas', '{scan_library}', 1);
  PERFORM pg_temp.ok(got = ARRAY[ids[3]], 'the highest priority comes first');
  SELECT array_agg(id) INTO got FROM claim_jobs('nas', '{scan_library}', 1);
  PERFORM pg_temp.ok(got = ARRAY[ids[1]], 'then the lowest id');

  -- ---- Expired leases are requeued first, once, and then count against the limit like any job
  SELECT * INTO old FROM jobs WHERE id = ids[3];
  UPDATE jobs SET lease_expires_at = now() - interval '1 second' WHERE id IN (ids[1], ids[3]);
  SELECT array_agg(id) INTO got FROM claim_jobs('nas', '{scan_library}', 1);
  PERFORM pg_temp.ok(got = ARRAY[ids[3]], 'an expired job is claimed again, by its priority');
  PERFORM pg_temp.ok((SELECT status = 'queued' AND attempts = 1 AND error_code = 'lease_expired' FROM jobs WHERE id = ids[1]),
    'the other expired job waits in the queue');
  PERFORM pg_temp.ok((SELECT attempts = 2 AND lease_token <> old.lease_token FROM jobs WHERE id = ids[3]),
    'with a new attempt and a new lease');
  PERFORM pg_temp.ok((SELECT count(*) FROM jobs WHERE job_type = 'scan_library' AND status = 'running') = 1,
    'still one running job');

  -- ---- Limit 0 claims nothing
  SELECT count(*) INTO n FROM claim_jobs('nas', '{scan_library}', 0);
  PERFORM pg_temp.ok(n = 0, 'limit 0 claims nothing');
  PERFORM pg_temp.ok((SELECT count(*) FROM jobs WHERE job_type = 'scan_library' AND status = 'queued') = 2,
    'and leaves the queue as it was');
END $$;
ROLLBACK;
