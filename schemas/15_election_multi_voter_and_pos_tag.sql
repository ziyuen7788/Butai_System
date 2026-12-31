ALTER TABLE elections ADD COLUMN IF NOT EXISTS position_tag_name VARCHAR(64);
ALTER TABLE elections ADD COLUMN IF NOT EXISTS voter_role_ids JSONB NOT NULL DEFAULT '[]'::jsonb;
UPDATE elections
SET voter_role_ids = jsonb_build_array(voter_role_id)
WHERE voter_role_id IS NOT NULL AND (voter_role_ids IS NULL OR jsonb_array_length(voter_role_ids) = 0);
