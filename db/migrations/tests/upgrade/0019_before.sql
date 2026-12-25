-- Runs on a database migrated up to 0018 and is committed: three queued scans and one running scan
-- whose lease has expired, as a runner that stopped would leave them. 0019_after.sql claims them with
-- the new claim_jobs. All data is synthetic.
\ir ../helpers.sql
DO $$
DECLARE r jobs;
BEGIN
  PERFORM enqueue_job('scan_library', 'upgrade:' || i) FROM generate_series(1, 4) i;
  SELECT * INTO r FROM claim_jobs('nas', '{scan_library}', 1);
  PERFORM pg_temp.ok(r.dedupe_key = 'upgrade:1', 'the first scan is running before 0019');
  UPDATE jobs SET lease_expires_at = now() - interval '1 second' WHERE id = r.id;
END $$;
