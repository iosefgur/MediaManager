-- PostgreSQL job queue, and the crash-safe log of filesystem changes.

-- A new job type is one INSERT in a later migration.
CREATE TABLE job_types (
  job_type       text PRIMARY KEY,
  executor       text NOT NULL CHECK (executor IN ('nas', 'worker')),
  priority       integer NOT NULL,               -- higher runs first
  max_attempts   integer NOT NULL CHECK (max_attempts BETWEEN 1 AND 20),
  lease_seconds  integer NOT NULL CHECK (lease_seconds BETWEEN 15 AND 3600)
);
INSERT INTO job_types VALUES
  ('move_files',       'nas',    90, 3, 120),
  ('extract_metadata', 'nas',    60, 3, 120),
  ('make_previews',    'nas',    50, 3, 120),
  ('derive_tags',      'nas',    40, 3, 60),
  ('write_xmp',        'nas',    30, 5, 60),
  ('suggest_people',   'nas',    30, 3, 120),
  ('suggest_places',   'nas',    20, 3, 300),
  ('scan_library',     'nas',    10, 5, 300),
  ('embed_text',       'worker', 100, 2, 15),
  ('answer_question',  'worker', 80, 3, 300),
  ('detect_faces',     'worker', 50, 5, 300),
  ('embed_image',      'worker', 40, 5, 300),
  ('cluster_faces',    'worker', 30, 3, 1800),
  ('describe_image',   'worker', 20, 5, 300);

CREATE TABLE jobs (
  id                bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  job_type          text NOT NULL REFERENCES job_types,
  dedupe_key        text NOT NULL,
  asset_id          bigint REFERENCES assets ON DELETE CASCADE,
  payload           jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(payload) = 'object'),
  priority          integer NOT NULL,
  status            text NOT NULL DEFAULT 'queued'
                    CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled')),
  rerun             boolean NOT NULL DEFAULT false,  -- requested again while running
  attempts          integer NOT NULL DEFAULT 0,
  max_attempts      integer NOT NULL,
  run_after         timestamptz NOT NULL DEFAULT now(),
  lease_token       uuid,
  lease_expires_at  timestamptz,
  worker_id         bigint REFERENCES workers,
  progress          jsonb,
  error_code        text,
  error_message     text,
  created_by        bigint REFERENCES users,
  created_at        timestamptz NOT NULL DEFAULT now(),
  started_at        timestamptz,
  finished_at       timestamptz,
  CHECK ((status = 'running') = (lease_expires_at IS NOT NULL)),
  CHECK (status <> 'running' OR lease_token IS NOT NULL)
);
CREATE UNIQUE INDEX jobs_one_live ON jobs (job_type, dedupe_key) WHERE status IN ('queued', 'running');
CREATE INDEX jobs_claim ON jobs (job_type, priority DESC, id) WHERE status = 'queued';
CREATE INDEX jobs_lease ON jobs (lease_expires_at) WHERE status = 'running';
CREATE INDEX jobs_asset ON jobs (asset_id) WHERE asset_id IS NOT NULL;

-- Returns the live job for this key. If one is already running it will run once more, so a change
-- made while it ran is not missed. Listeners on channel mm_jobs get the executor name.
CREATE FUNCTION enqueue_job(
  p_job_type text, p_dedupe_key text, p_asset_id bigint DEFAULT NULL, p_payload jsonb DEFAULT '{}',
  p_priority integer DEFAULT NULL, p_created_by bigint DEFAULT NULL) RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE t job_types; v_id bigint;
BEGIN
  SELECT * INTO t FROM job_types WHERE job_type = p_job_type;
  IF NOT FOUND THEN
    RAISE EXCEPTION 'unknown job type %', p_job_type USING ERRCODE = 'foreign_key_violation';
  END IF;
  INSERT INTO jobs AS j (job_type, dedupe_key, asset_id, payload, priority, max_attempts, created_by)
  VALUES (p_job_type, p_dedupe_key, p_asset_id, p_payload, coalesce(p_priority, t.priority), t.max_attempts, p_created_by)
  ON CONFLICT (job_type, dedupe_key) WHERE status IN ('queued', 'running') DO UPDATE
    SET payload = EXCLUDED.payload,
        priority = greatest(j.priority, EXCLUDED.priority),
        rerun = (j.status = 'running')
  RETURNING j.id INTO v_id;
  PERFORM pg_notify('mm_jobs', t.executor);
  RETURN v_id;
END $$;

-- Requeues expired leases, then leases up to p_limit jobs that all share one job type, so the
-- worker loads one model per batch. p_worker_id is NULL for the NAS job runner.
CREATE FUNCTION claim_jobs(p_executor text, p_job_types text[], p_limit integer, p_worker_id bigint DEFAULT NULL)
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
  WHERE id IN (SELECT id FROM jobs WHERE status = 'running' AND lease_expires_at < now() FOR UPDATE SKIP LOCKED);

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
  WHERE id IN (
    SELECT j.id FROM jobs j
    WHERE j.job_type = v_type AND j.status = 'queued' AND j.run_after <= now()
    ORDER BY j.priority DESC, j.id LIMIT p_limit FOR UPDATE SKIP LOCKED)
  RETURNING *;
END $$;

-- New lease expiry, or NULL when the lease is lost and the caller must drop the job.
CREATE FUNCTION heartbeat_job(p_id bigint, p_token uuid, p_progress jsonb DEFAULT NULL) RETURNS timestamptz
LANGUAGE sql AS $$
  UPDATE jobs j SET lease_expires_at = now() + make_interval(secs => t.lease_seconds),
                    progress = coalesce(p_progress, j.progress)
  FROM job_types t
  WHERE j.id = p_id AND j.lease_token = p_token AND j.status = 'running' AND t.job_type = j.job_type
  RETURNING j.lease_expires_at
$$;

-- Call first in the transaction that stores the results, and store them only on 'finished'.
--   finished: the row is locked and marked done (or queued again when a rerun was requested)
--   already_finished: a repeat of a completed call; report success, store nothing
--   lease_lost: somebody else owns the job now; store nothing
CREATE FUNCTION finish_job(p_id bigint, p_token uuid) RETURNS text LANGUAGE plpgsql AS $$
DECLARE j jobs;
BEGIN
  SELECT * INTO j FROM jobs WHERE id = p_id FOR UPDATE;
  IF NOT FOUND OR j.lease_token IS DISTINCT FROM p_token THEN RETURN 'lease_lost'; END IF;
  IF j.status <> 'running' THEN RETURN 'already_finished'; END IF;
  UPDATE jobs SET
    status = CASE WHEN j.rerun THEN 'queued' ELSE 'done' END,
    attempts = CASE WHEN j.rerun THEN 0 ELSE j.attempts END,
    finished_at = CASE WHEN j.rerun THEN NULL ELSE now() END,
    rerun = false, lease_expires_at = NULL          -- lease_token stays, to recognise repeats
  WHERE id = p_id;
  RETURN 'finished';
END $$;

-- Returns the new status ('queued' or 'failed'), or NULL when the lease is lost.
-- p_release gives the job back unharmed (clean shutdown) and does not use up an attempt.
CREATE FUNCTION fail_job(p_id bigint, p_token uuid, p_code text, p_message text,
                         p_retry boolean DEFAULT true, p_release boolean DEFAULT false) RETURNS text
LANGUAGE sql AS $$
  UPDATE jobs SET
    status = CASE WHEN p_release OR rerun OR (p_retry AND attempts < max_attempts) THEN 'queued' ELSE 'failed' END,
    finished_at = CASE WHEN p_release OR rerun OR (p_retry AND attempts < max_attempts) THEN NULL ELSE now() END,
    run_after = CASE WHEN p_release OR rerun THEN now()
                     ELSE now() + least(interval '1 hour', interval '30 seconds' * 2 ^ (attempts - 1)) END,
    attempts = CASE WHEN rerun THEN 0 WHEN p_release THEN attempts - 1 ELSE attempts END,
    rerun = false, lease_token = NULL, lease_expires_at = NULL,
    error_code = CASE WHEN p_release THEN NULL ELSE p_code END,
    error_message = CASE WHEN p_release THEN NULL ELSE left(p_message, 2000) END
  WHERE id = p_id AND lease_token = p_token AND status = 'running'
  RETURNING status
$$;

-- Invariant 3. Takes transaction advisory locks for the given paths in a fixed order, so two
-- callers that need the same paths cannot deadlock.
CREATE FUNCTION lock_paths(VARIADIC p_paths text[]) RETURNS void LANGUAGE plpgsql AS $$
DECLARE k bigint;
BEGIN
  FOR k IN SELECT DISTINCT hashtextextended(mm_path_key(p), 0) FROM unnest(p_paths) p
           WHERE p IS NOT NULL ORDER BY 1 LOOP
    PERFORM pg_advisory_xact_lock(k);
  END LOOP;
END $$;

-- Committed as 'pending' before the filesystem is touched, then set to 'done' in the transaction
-- that updates asset_files. Pending rows found at startup are recovered (docs/architecture.md).
CREATE TABLE fs_operations (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  operation        text NOT NULL CHECK (operation IN ('move_file', 'create_file', 'create_folder')),
  status           text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'done', 'failed')),
  job_id           bigint REFERENCES jobs ON DELETE SET NULL,
  asset_file_id    bigint REFERENCES asset_files ON DELETE SET NULL,
  source_path      text,
  dest_path        text NOT NULL CHECK (dest_path <> ''),
  source_path_key  text COLLATE "C" GENERATED ALWAYS AS (mm_path_key(source_path)) STORED,
  dest_path_key    text COLLATE "C" NOT NULL GENERATED ALWAYS AS (mm_path_key(dest_path)) STORED,
  content_hash     bytea CHECK (octet_length(content_hash) = 32),
  has_sidecar      boolean NOT NULL DEFAULT false,   -- <file>.xmp moves with the file
  detail           jsonb NOT NULL DEFAULT '{}',      -- create_file: derived_from_id, derivation_kind
  requested_by     bigint NOT NULL REFERENCES users,
  error_code       text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  finished_at      timestamptz,
  CHECK ((operation = 'move_file') = (source_path IS NOT NULL)),
  CHECK (operation = 'create_folder' OR content_hash IS NOT NULL),
  CHECK (operation <> 'move_file' OR status <> 'pending' OR asset_file_id IS NOT NULL),
  CHECK ((status = 'pending') = (finished_at IS NULL)),
  CHECK ((status = 'failed') = (error_code IS NOT NULL))
);
CREATE UNIQUE INDEX fs_operations_pending_file ON fs_operations (asset_file_id) WHERE status = 'pending';
CREATE UNIQUE INDEX fs_operations_pending_dest ON fs_operations (dest_path_key) WHERE status = 'pending';
CREATE INDEX fs_operations_job ON fs_operations (job_id);

-- The watcher ignores events on these paths until they expire.
CREATE TABLE suppression_tokens (
  fs_operation_id  bigint NOT NULL REFERENCES fs_operations ON DELETE CASCADE,
  path_key         text COLLATE "C" NOT NULL,
  expires_at       timestamptz NOT NULL,
  PRIMARY KEY (path_key, fs_operation_id)
);

-- Tokens are written with the operation, so no caller can forget them.
CREATE FUNCTION fs_operations_tokens() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO suppression_tokens (fs_operation_id, path_key, expires_at)
    SELECT DISTINCT NEW.id, k, now() + interval '10 minutes'
    FROM unnest(ARRAY[NEW.source_path_key, NEW.dest_path_key]) k WHERE k IS NOT NULL;
  ELSE
    UPDATE suppression_tokens SET expires_at = now() + interval '30 seconds' WHERE fs_operation_id = NEW.id;
  END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER fs_operations_tokens_insert AFTER INSERT ON fs_operations
  FOR EACH ROW EXECUTE FUNCTION fs_operations_tokens();
CREATE TRIGGER fs_operations_tokens_finish AFTER UPDATE OF status ON fs_operations
  FOR EACH ROW WHEN (OLD.status = 'pending' AND NEW.status <> 'pending')
  EXECUTE FUNCTION fs_operations_tokens();
