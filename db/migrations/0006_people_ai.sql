-- People, faces, search embeddings, descriptions, questions and remembered facts.

-- Names are not unique: relatives can share one. A merged person stays as a pointer.
CREATE TABLE persons (
  id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  name            text NOT NULL CHECK (btrim(name) <> '' AND length(name) <= 200),
  search_key      text NOT NULL GENERATED ALWAYS AS (mm_search_key(name)) STORED,
  cover_face_id   bigint,
  merged_into_id  bigint REFERENCES persons,
  created_by      bigint NOT NULL REFERENCES users,
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  revision        integer NOT NULL DEFAULT 1,
  CHECK (merged_into_id <> id)
);
CREATE TRIGGER persons_revision BEFORE UPDATE ON persons FOR EACH ROW EXECUTE FUNCTION bump_revision();

-- Groups of unnamed faces. Each clustering run replaces them; a cluster never gains faces later.
CREATE TABLE face_clusters (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  model_id    bigint NOT NULL REFERENCES ai_models,
  created_at  timestamptz NOT NULL DEFAULT now()
);

-- person_status: none, suggested (person_id is a guess), confirmed, ignored (a stranger),
-- not_a_face. Reprocessing updates matching rows in place; see docs/architecture.md.
CREATE TABLE faces (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  asset_id         bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  model_id         bigint NOT NULL REFERENCES ai_models,
  x                real NOT NULL,               -- box as fractions of the displayed image
  y                real NOT NULL,
  w                real NOT NULL,
  h                real NOT NULL,
  detection_score  real NOT NULL CHECK (detection_score BETWEEN 0 AND 1),
  embedding        vector(512) NOT NULL,
  cluster_id       bigint REFERENCES face_clusters ON DELETE SET NULL,
  person_id        bigint REFERENCES persons,
  person_status    text NOT NULL DEFAULT 'none'
                   CHECK (person_status IN ('none', 'suggested', 'confirmed', 'ignored', 'not_a_face')),
  match_score      real,                        -- cosine similarity behind a suggestion
  decided_by       bigint REFERENCES users,
  decided_at       timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  revision         integer NOT NULL DEFAULT 1,
  CHECK (x >= 0 AND y >= 0 AND w > 0 AND h > 0 AND x + w <= 1.001 AND y + h <= 1.001),
  CHECK ((person_status IN ('suggested', 'confirmed')) = (person_id IS NOT NULL)),
  CHECK ((person_status IN ('confirmed', 'ignored', 'not_a_face')) = (decided_by IS NOT NULL)),
  CHECK (decided_by IS NULL OR decided_at IS NOT NULL)
);
CREATE INDEX faces_asset ON faces (asset_id);
CREATE INDEX faces_person ON faces (person_id, person_status, id) WHERE person_id IS NOT NULL;
CREATE INDEX faces_cluster ON faces (cluster_id) WHERE cluster_id IS NOT NULL;
-- halfvec halves the index size. Queries must use this exact expression and predicate.
CREATE INDEX faces_confirmed_hnsw ON faces
  USING hnsw ((embedding::halfvec(512)) halfvec_cosine_ops) WHERE person_status = 'confirmed';
ALTER TABLE persons ADD FOREIGN KEY (cover_face_id) REFERENCES faces ON DELETE SET NULL;
CREATE INDEX persons_cover ON persons (cover_face_id) WHERE cover_face_id IS NOT NULL;

-- "This is not that person": never suggest the pair again.
CREATE TABLE face_rejections (
  face_id     bigint NOT NULL REFERENCES faces ON DELETE CASCADE,
  person_id   bigint NOT NULL REFERENCES persons,
  decided_by  bigint NOT NULL REFERENCES users,
  decided_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (face_id, person_id)
);
CREATE INDEX face_rejections_person ON face_rejections (person_id);

CREATE TRIGGER faces_protect BEFORE UPDATE OR DELETE ON faces
  FOR EACH ROW WHEN (pg_trigger_depth() = 0)
  EXECUTE FUNCTION protect_human_decision('person_id', 'person_status', 'decided_by');
CREATE TRIGGER faces_revision BEFORE UPDATE ON faces FOR EACH ROW EXECUTE FUNCTION bump_revision();

-- A face that carries a rejection also holds a human decision, so it may not be deleted either.
CREATE FUNCTION faces_keep_rejections() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM face_rejections WHERE face_id = OLD.id) THEN
    RAISE EXCEPTION 'face % has rejected suggestions', OLD.id USING ERRCODE = 'restrict_violation';
  END IF;
  RETURN OLD;
END $$;
CREATE TRIGGER faces_keep_rejections BEFORE DELETE ON faces
  FOR EACH ROW WHEN (pg_trigger_depth() = 0) EXECUTE FUNCTION faces_keep_rejections();

CREATE FUNCTION faces_check_person() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM persons WHERE id = NEW.person_id AND merged_into_id IS NOT NULL) THEN
    RAISE EXCEPTION 'person % was merged into another person', NEW.person_id USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.person_status = 'suggested' AND EXISTS (
       SELECT 1 FROM face_rejections WHERE face_id = NEW.id AND person_id = NEW.person_id) THEN
    RAISE EXCEPTION 'person % was already rejected for face %', NEW.person_id, NEW.id USING ERRCODE = 'check_violation';
  END IF;
  IF NEW.person_status = 'confirmed' THEN       -- a later confirmation overrides a rejection
    DELETE FROM face_rejections WHERE face_id = NEW.id AND person_id = NEW.person_id;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER faces_check_person BEFORE INSERT OR UPDATE OF person_id, person_status ON faces
  FOR EACH ROW WHEN (NEW.person_id IS NOT NULL) EXECUTE FUNCTION faces_check_person();

CREATE TABLE asset_embeddings (
  asset_id    bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  model_id    bigint NOT NULL REFERENCES ai_models,
  embedding   vector(768) NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (asset_id, model_id)
);
CREATE INDEX asset_embeddings_hnsw ON asset_embeddings
  USING hnsw ((embedding::halfvec(768)) halfvec_cosine_ops);

-- Text queries already embedded by the PC, so repeated searches work while it is off.
CREATE TABLE query_embeddings (
  model_id      bigint NOT NULL REFERENCES ai_models,
  query_key     text COLLATE "C" NOT NULL CHECK (length(query_key) <= 500),   -- mm_search_key(query)
  embedding     vector(768) NOT NULL,
  last_used_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (model_id, query_key)
);

-- At most one family description per photo, plus one per model and language.
CREATE TABLE asset_descriptions (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  asset_id    bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  source      text NOT NULL CHECK (source IN ('ai', 'human')),
  model_id    bigint REFERENCES ai_models,
  language    text NOT NULL CHECK (language ~ '^[a-z]{2}$'),
  body        text NOT NULL CHECK (btrim(body) <> '' AND length(body) <= 5000),
  status      text NOT NULL CHECK (status IN ('auto', 'confirmed', 'rejected')),
  decided_by  bigint REFERENCES users,
  decided_at  timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  revision    integer NOT NULL DEFAULT 1,
  CHECK ((source = 'ai') = (model_id IS NOT NULL)),
  CHECK (source = 'ai' OR status <> 'auto'),
  CHECK ((status = 'auto') = (decided_by IS NULL)),
  CHECK (decided_by IS NULL OR decided_at IS NOT NULL)
);
CREATE UNIQUE INDEX asset_descriptions_human ON asset_descriptions (asset_id) WHERE source = 'human';
CREATE UNIQUE INDEX asset_descriptions_ai ON asset_descriptions (asset_id, model_id, language) WHERE source = 'ai';
CREATE INDEX asset_descriptions_search ON asset_descriptions
  USING gin (mm_search_key(body) gin_trgm_ops) WHERE status <> 'rejected';
CREATE TRIGGER asset_descriptions_protect BEFORE UPDATE OR DELETE ON asset_descriptions
  FOR EACH ROW WHEN (pg_trigger_depth() = 0)
  EXECUTE FUNCTION protect_human_decision('body', 'status', 'decided_by');
CREATE TRIGGER asset_descriptions_revision BEFORE UPDATE ON asset_descriptions
  FOR EACH ROW EXECUTE FUNCTION bump_revision();

-- origin 'ai': the app asks the family. origin 'user': a person asks about a photo and the model
-- answers. Dismissed questions stay, so dedupe_key stops them from being asked again.
CREATE TABLE ai_questions (
  id               bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  origin           text NOT NULL CHECK (origin IN ('ai', 'user')),
  kind             text NOT NULL CHECK (kind IN ('person', 'place', 'date', 'open')),
  asset_id         bigint NOT NULL REFERENCES assets ON DELETE CASCADE,
  face_id          bigint REFERENCES faces ON DELETE CASCADE,
  question         text NOT NULL CHECK (btrim(question) <> '' AND length(question) <= 500),
  status           text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'answered', 'dismissed')),
  answer           text,
  asked_by         bigint REFERENCES users,
  answered_by      bigint REFERENCES users,
  answer_model_id  bigint REFERENCES ai_models,
  dedupe_key       text UNIQUE,
  created_at       timestamptz NOT NULL DEFAULT now(),
  closed_at        timestamptz,
  CHECK ((origin = 'user') = (asked_by IS NOT NULL)),
  CHECK ((origin = 'ai') = (dedupe_key IS NOT NULL)),
  CHECK (origin = 'ai' OR kind = 'open'),
  CHECK ((kind = 'person') = (face_id IS NOT NULL)),
  CHECK ((status = 'open') = (closed_at IS NULL)),
  CHECK ((status = 'answered') = (answer IS NOT NULL)),
  CHECK (status <> 'answered' OR CASE origin WHEN 'user' THEN answer_model_id ELSE answered_by END IS NOT NULL)
);
CREATE INDEX ai_questions_open ON ai_questions (origin, id) WHERE status = 'open';
CREATE INDEX ai_questions_asset ON ai_questions (asset_id);
CREATE INDEX ai_questions_face ON ai_questions (face_id) WHERE face_id IS NOT NULL;

-- Facts come only from people, so confirmed_by is required.
CREATE TABLE ai_facts (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id     bigint REFERENCES persons,
  place_id      bigint REFERENCES places,
  asset_id      bigint REFERENCES assets ON DELETE CASCADE,
  statement     text NOT NULL CHECK (btrim(statement) <> '' AND length(statement) <= 1000),
  question_id   bigint REFERENCES ai_questions ON DELETE SET NULL,
  status        text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retracted')),
  confirmed_by  bigint NOT NULL REFERENCES users,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  revision      integer NOT NULL DEFAULT 1
);
CREATE INDEX ai_facts_person ON ai_facts (person_id) WHERE person_id IS NOT NULL;
CREATE TRIGGER ai_facts_revision BEFORE UPDATE ON ai_facts FOR EACH ROW EXECUTE FUNCTION bump_revision();

-- Moves everything known about p_source to p_target. Faces keep the person who confirmed them.
CREATE FUNCTION merge_persons(p_source bigint, p_target bigint) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  PERFORM 1 FROM persons WHERE id IN (p_source, p_target) ORDER BY id FOR UPDATE;
  IF p_source = p_target OR (SELECT count(*) FROM persons
       WHERE id IN (p_source, p_target) AND merged_into_id IS NULL) <> 2 THEN
    RAISE EXCEPTION 'both people must exist, differ and not be merged already' USING ERRCODE = 'check_violation';
  END IF;
  -- "Not the source" now also means "not the target", unless a person confirmed the face.
  INSERT INTO face_rejections (face_id, person_id, decided_by, decided_at)
  SELECT r.face_id, p_target, r.decided_by, r.decided_at
  FROM face_rejections r JOIN faces f ON f.id = r.face_id
  WHERE r.person_id = p_source
    AND NOT (f.person_status = 'confirmed' AND f.person_id IN (p_source, p_target))
  ON CONFLICT DO NOTHING;
  DELETE FROM face_rejections WHERE person_id = p_source;
  -- Drop suggestions that this rules out, then move the rest.
  UPDATE faces f SET person_id = NULL, person_status = 'none', match_score = NULL
  WHERE f.person_status = 'suggested' AND f.person_id IN (p_source, p_target)
    AND EXISTS (SELECT 1 FROM face_rejections r WHERE r.face_id = f.id AND r.person_id = p_target);
  UPDATE faces SET person_id = p_target,
                   decided_at = CASE WHEN decided_by IS NULL THEN decided_at ELSE clock_timestamp() END
  WHERE person_id = p_source;
  UPDATE ai_facts SET person_id = p_target WHERE person_id = p_source;
  UPDATE persons SET merged_into_id = p_target WHERE id = p_source OR merged_into_id = p_source;
END $$;
