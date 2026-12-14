-- Photos that cannot be shown, and checks for two columns whose values the contract now fixes.

-- Why no previews can be made of this content. Set by make_previews or extract_metadata when they
-- give up on the photo; cleared by make_previews when it succeeds. New content is a new asset, so
-- it starts clean. Clients find these photos with the `unreadable` filter.
ALTER TABLE assets ADD COLUMN read_error text
  CONSTRAINT assets_read_error_check CHECK (read_error IN ('corrupt_image', 'image_too_large'));
CREATE INDEX assets_unreadable ON assets (id) WHERE read_error IS NOT NULL;

-- evidence: why a place was suggested. {"asset_ids": [up to 10 photo IDs, strongest first],
-- "folder_id": <folder whose name matched>}. Both keys are optional; others are ignored.
-- CASE, not AND, guards jsonb_array_length: SQL does not promise to evaluate AND left to right.
ALTER TABLE asset_locations ADD CONSTRAINT asset_locations_evidence_check CHECK (
  CASE
    WHEN evidence IS NULL THEN true
    WHEN source NOT IN ('nearby_photos', 'folder_name') OR jsonb_typeof(evidence) <> 'object' THEN false
    ELSE
      CASE jsonb_typeof(evidence -> 'asset_ids')
        WHEN 'array' THEN jsonb_array_length(evidence -> 'asset_ids') <= 10
          AND NOT jsonb_path_exists(evidence, '$.asset_ids[*] ? (@.type() != "number" || @ < 1 || @ != @.floor())')
        ELSE evidence -> 'asset_ids' IS NULL
      END
      AND CASE jsonb_typeof(evidence -> 'folder_id')
        WHEN 'number' THEN NOT jsonb_path_exists(evidence, '$.folder_id ? (@ < 1 || @ != @.floor())')
        ELSE evidence -> 'folder_id' IS NULL
      END
  END);
COMMENT ON COLUMN asset_locations.evidence IS
  'Suggestions only: {"asset_ids": [<=10 photo ids, strongest first], "folder_id": id}; both optional.';

-- The codes of FileOperation.error_code in docs/openapi.yaml.
ALTER TABLE fs_operations ADD CONSTRAINT fs_operations_error_code_check
  CHECK (error_code IN ('destination_exists', 'source_missing', 'source_changed', 'io_error'));
