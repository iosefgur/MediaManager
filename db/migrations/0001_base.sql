-- Extensions, shared functions, accounts, workers, AI model registry, settings, audit log.
-- Rules for every migration file: no BEGIN/COMMIT (the runner wraps each file in one
-- transaction), forward-only, never edited after release. See docs/architecture.md.

DO $$
BEGIN
  IF current_setting('server_encoding') <> 'UTF8' THEN
    RAISE EXCEPTION 'database encoding must be UTF8, found %', current_setting('server_encoding');
  END IF;
END $$;

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- Lookup key for paths. The share is case-insensitive, and Hebrew or accented names may arrive
-- composed (NFC) or decomposed (NFD). The stored name is never altered.
CREATE FUNCTION mm_path_key(p text) RETURNS text
  LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
  AS $$ SELECT pg_catalog.lower(normalize(p, NFC) COLLATE pg_catalog."und-x-icu") $$;

-- Lookup key for human text: also folds compatibility forms, removes Hebrew vowel points and
-- invisible direction marks, and turns the maqaf into a space.
CREATE FUNCTION mm_search_key(p text) RETURNS text
  LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
  AS $$
    SELECT pg_catalog.btrim(pg_catalog.lower(pg_catalog.replace(pg_catalog.regexp_replace(
      normalize(p, NFKC),
      '[֑-ׇֽֿׁׂׅׄ‎‏‪-‮⁦-⁩]', '', 'g'),
      U&'\05BE', ' ') COLLATE pg_catalog."und-x-icu"))
  $$;

CREATE FUNCTION mm_join_path(p_parent text, p_name text) RETURNS text
  LANGUAGE sql IMMUTABLE PARALLEL SAFE
  AS $$ SELECT CASE WHEN coalesce(p_parent, '') = '' THEN p_name ELSE p_parent || '/' || p_name END $$;

-- One path component: no separators, control characters or dot segments.
CREATE FUNCTION mm_valid_name(p text) RETURNS boolean
  LANGUAGE sql IMMUTABLE PARALLEL SAFE
  AS $$ SELECT p <> '' AND p NOT IN ('.', '..') AND octet_length(p) <= 255
           AND p !~ '[/\\\u0001-\u001F]' $$;

-- Optimistic concurrency: callers use UPDATE ... WHERE id = $1 AND revision = $2.
CREATE FUNCTION bump_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.revision := OLD.revision + 1;
  NEW.updated_at := now();
  RETURN NEW;
END $$;

CREATE FUNCTION forbid_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'restrict_violation';
END $$;

-- Invariant 5 (user input wins). Protects rows with decided_by/decided_at. Trigger arguments name
-- the columns that make up the decision. A new human decision always sets
-- decided_at = clock_timestamp(); any other writer that touches a decided row fails loudly.
CREATE FUNCTION protect_human_decision() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE col text;
BEGIN
  IF OLD.decided_by IS NULL THEN
    RETURN CASE TG_OP WHEN 'DELETE' THEN OLD ELSE NEW END;
  END IF;
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'cannot delete a human decision in %', TG_TABLE_NAME USING ERRCODE = 'restrict_violation';
  END IF;
  IF NEW.decided_at IS NOT DISTINCT FROM OLD.decided_at THEN
    FOREACH col IN ARRAY TG_ARGV LOOP
      IF to_jsonb(NEW) -> col IS DISTINCT FROM to_jsonb(OLD) -> col THEN
        RAISE EXCEPTION 'cannot overwrite a human decision (%.%)', TG_TABLE_NAME, col
          USING ERRCODE = 'restrict_violation';
      END IF;
    END LOOP;
  END IF;
  RETURN NEW;
END $$;

-- Users are disabled, never deleted: confirmations, sets and the audit log refer to them.
CREATE TABLE users (
  id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  username       text NOT NULL CHECK (username ~ '^[A-Za-z0-9._-]{2,40}$'),
  display_name   text NOT NULL CHECK (btrim(display_name) <> ''),
  password_hash  text NOT NULL CHECK (password_hash LIKE '$argon2id$%'),
  role           text NOT NULL DEFAULT 'member' CHECK (role IN ('admin', 'member')),
  is_active      boolean NOT NULL DEFAULT true,
  failed_logins  integer NOT NULL DEFAULT 0,
  locked_until   timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX users_username_key ON users (lower(username));
CREATE UNIQUE INDEX users_single_admin ON users (role) WHERE role = 'admin' AND is_active;

-- Only the SHA-256 of a random 32-byte token is stored.
CREATE TABLE sessions (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  token_hash    bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
  user_id       bigint NOT NULL REFERENCES users ON DELETE CASCADE,
  client_name   text NOT NULL DEFAULT '',
  created_at    timestamptz NOT NULL DEFAULT now(),
  last_used_at  timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz NOT NULL,
  CHECK (expires_at > created_at)
);
CREATE INDEX sessions_user ON sessions (user_id);

CREATE TABLE workers (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name          text NOT NULL UNIQUE,
  token_hash    bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
  job_types     text[] NOT NULL DEFAULT '{}',   -- what it last offered to run
  last_seen_at  timestamptz,
  revoked_at    timestamptz,
  created_by    bigint NOT NULL REFERENCES users,
  created_at    timestamptz NOT NULL DEFAULT now()
);

-- Every AI result refers to one row here, which fixes the model name and version.
CREATE TABLE ai_models (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  kind        text NOT NULL CHECK (kind IN ('face', 'embedding', 'caption')),
  provider    text NOT NULL DEFAULT 'local' CHECK (provider IN ('local', 'gemini')),
  name        text NOT NULL,
  version     text NOT NULL CHECK (version <> ''),  -- weights, precision and prompt revision
  is_active   boolean NOT NULL DEFAULT false,
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (kind, provider, name, version)
);
CREATE UNIQUE INDEX ai_models_one_active ON ai_models (kind) WHERE is_active;

CREATE TABLE app_settings (
  id              boolean PRIMARY KEY DEFAULT true CHECK (id),
  gemini_enabled  boolean NOT NULL DEFAULT false,
  updated_by      bigint REFERENCES users,
  updated_at      timestamptz NOT NULL DEFAULT now(),
  revision        integer NOT NULL DEFAULT 1,
  CHECK (NOT gemini_enabled OR updated_by IS NOT NULL)
);
INSERT INTO app_settings DEFAULT VALUES;
CREATE TRIGGER app_settings_revision BEFORE UPDATE ON app_settings
  FOR EACH ROW EXECUTE FUNCTION bump_revision();

-- Also identifies bulk changes: the id of a bulk row is the batch_id used to undo it.
CREATE TABLE audit_log (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at           timestamptz NOT NULL DEFAULT now(),
  user_id      bigint REFERENCES users,
  worker_id    bigint REFERENCES workers,
  action       text NOT NULL,
  entity_type  text NOT NULL,
  entity_id    bigint,
  detail       jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX audit_log_entity ON audit_log (entity_type, entity_id, id);
CREATE TRIGGER audit_log_append_only BEFORE UPDATE OR DELETE ON audit_log
  FOR EACH ROW EXECUTE FUNCTION forbid_change();
