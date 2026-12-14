\ir helpers.sql
BEGIN;
DO $$
DECLARE a bigint; b bigint; id1 bigint; id2 bigint; j jobs; k jobs; n integer;
        ai text[] := ARRAY['embed_image', 'describe_image', 'embed_text'];
BEGIN
  a := pg_temp.new_asset('a'); b := pg_temp.new_asset('b');
  PERFORM pg_temp.fails($q$SELECT enqueue_job('nonsense', 'x')$q$, '23503', 'unknown job type');

  -- Deduplication, priority and one job type per claim.
  id1 := enqueue_job('embed_image', 'asset:' || a, a);
  PERFORM pg_temp.ok(enqueue_job('embed_image', 'asset:' || a, a, '{"n": 2}', 45) = id1, 'same live job');
  PERFORM pg_temp.ok((SELECT priority = 45 AND payload = '{"n": 2}' AND NOT rerun FROM jobs WHERE id = id1), 'queued job is updated');
  id2 := enqueue_job('embed_image', 'asset:' || b, b);
  PERFORM enqueue_job('describe_image', 'asset:' || a, a);
  PERFORM enqueue_job('make_previews', 'asset:' || a, a);
  SELECT count(*) INTO n FROM claim_jobs('worker', ARRAY['make_previews'], 10);
  PERFORM pg_temp.ok(n = 0, 'a worker cannot claim NAS jobs');
  SELECT count(*), min(id) INTO n, id1 FROM claim_jobs('worker', ai, 1);
  PERFORM pg_temp.ok(n = 1, 'limit is respected');
  SELECT * INTO j FROM jobs WHERE id = id1;
  PERFORM pg_temp.ok(j.job_type = 'embed_image' AND j.status = 'running' AND j.attempts = 1, 'highest priority first');
  SELECT count(*) INTO n FROM claim_jobs('worker', ai, 10) c WHERE c.id = id2 AND c.job_type = 'embed_image';
  PERFORM pg_temp.ok(n = 1 AND (SELECT count(*) FROM jobs WHERE status = 'running') = 2, 'one job type per claim');

  -- Heartbeat and finish need the current token; a repeated finish is harmless.
  PERFORM pg_temp.ok(heartbeat_job(j.id, gen_random_uuid()) IS NULL, 'heartbeat with a wrong token');
  PERFORM pg_temp.ok(heartbeat_job(j.id, j.lease_token, '{"done": 1}') > now(), 'heartbeat');
  PERFORM pg_temp.ok(finish_job(j.id, gen_random_uuid()) = 'lease_lost', 'finish with a wrong token');
  PERFORM pg_temp.ok(finish_job(j.id, j.lease_token) = 'finished', 'finish');
  PERFORM pg_temp.ok(finish_job(j.id, j.lease_token) = 'already_finished', 'finish again');
  PERFORM pg_temp.ok(fail_job(j.id, j.lease_token, 'x', 'x') IS NULL, 'a finished job cannot fail');

  -- A worker dies: the job goes to somebody else, and the late worker is refused.
  SELECT * INTO j FROM jobs WHERE id = id2;
  UPDATE jobs SET lease_expires_at = now() - interval '1 second' WHERE id = id2;
  SELECT * INTO k FROM claim_jobs('worker', ARRAY['embed_image'], 1);
  PERFORM pg_temp.ok(k.id = id2 AND k.attempts = 2 AND k.lease_token <> j.lease_token, 'expired lease is claimed again');
  PERFORM pg_temp.ok(finish_job(id2, j.lease_token) = 'lease_lost', 'late result is refused');

  -- Requested again while running: it runs once more.
  PERFORM pg_temp.ok(enqueue_job('embed_image', 'asset:' || b, b) = id2, 'still one live job');
  PERFORM pg_temp.ok(finish_job(id2, k.lease_token) = 'finished', 'finish with rerun');
  PERFORM pg_temp.ok((SELECT status = 'queued' AND attempts = 0 AND NOT rerun FROM jobs WHERE id = id2), 'queued for the rerun');

  -- Release does not use an attempt; failures back off, then stop.
  SELECT * INTO j FROM claim_jobs('worker', ARRAY['embed_image'], 1);
  PERFORM pg_temp.ok(fail_job(j.id, j.lease_token, NULL, NULL, p_release => true) = 'queued', 'release');
  PERFORM pg_temp.ok((SELECT attempts = 0 AND error_code IS NULL FROM jobs WHERE id = j.id), 'release keeps the attempt');
  FOR n IN 1..5 LOOP
    UPDATE jobs SET run_after = now() WHERE id = j.id;
    SELECT * INTO k FROM claim_jobs('worker', ARRAY['embed_image'], 1);
    PERFORM pg_temp.ok(fail_job(k.id, k.lease_token, 'oom', 'synthetic') = CASE WHEN n < 5 THEN 'queued' ELSE 'failed' END,
      'attempt ' || n);
  END LOOP;
  PERFORM pg_temp.ok((SELECT run_after > now() FROM jobs WHERE id = j.id), 'back-off');

  -- Crashing on every attempt also ends in failure.
  id1 := enqueue_job('embed_text', 'q');
  FOR n IN 1..2 LOOP
    PERFORM claim_jobs('worker', ARRAY['embed_text'], 1);
    UPDATE jobs SET lease_expires_at = now() - interval '1 second' WHERE id = id1;
  END LOOP;
  PERFORM claim_jobs('worker', ARRAY['embed_text'], 1);
  PERFORM pg_temp.ok((SELECT status = 'failed' AND error_code = 'lease_expired' FROM jobs WHERE id = id1), 'bounded crashes');

  -- A non-retryable failure stops at once.
  SELECT * INTO j FROM claim_jobs('worker', ARRAY['describe_image'], 1);
  PERFORM pg_temp.ok(fail_job(j.id, j.lease_token, 'bad_image', 'synthetic', p_retry => false) = 'failed', 'permanent failure');
END $$;
ROLLBACK;
