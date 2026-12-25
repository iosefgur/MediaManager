-- After 0019: the same claim_jobs signature works on the old rows; the expired scan is requeued and
-- claimed again first, and a claim with limit 1 leases exactly one job.
\ir ../helpers.sql
BEGIN;
DO $$
DECLARE got text[];
BEGIN
  PERFORM pg_temp.ok((SELECT count(*) FROM pg_proc WHERE proname = 'claim_jobs') = 1, 'one claim_jobs, replaced in place');
  SELECT array_agg(dedupe_key) INTO got FROM claim_jobs('nas', '{scan_library}', 1);
  PERFORM pg_temp.ok(got = '{upgrade:1}', 'limit 1 claims exactly the expired scan again');
  PERFORM pg_temp.ok((SELECT attempts = 2 AND error_code IS NULL FROM jobs WHERE dedupe_key = 'upgrade:1'),
    'as its second attempt');
  SELECT array_agg(dedupe_key ORDER BY id) INTO got FROM claim_jobs('nas', '{scan_library}', 2);
  PERFORM pg_temp.ok(got = '{upgrade:2,upgrade:3}', 'limit 2 claims the next two');
  PERFORM pg_temp.ok((SELECT count(*) FROM jobs WHERE status = 'queued') = 1
                     AND (SELECT count(*) FROM jobs WHERE status = 'running') = 3, 'one scan still waits');
END $$;
ROLLBACK;
