ALTER TABLE elections ADD COLUMN IF NOT EXISTS candidate_role_ids JSONB NOT NULL DEFAULT '[]'::jsonb;
UPDATE elections
SET candidate_role_ids = jsonb_build_array(candidate_role_id)
WHERE candidate_role_id IS NOT NULL AND (candidate_role_ids IS NULL OR jsonb_array_length(candidate_role_ids) = 0);
