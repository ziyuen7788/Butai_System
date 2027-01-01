ALTER TABLE onboarding_forum_configs ADD COLUMN IF NOT EXISTS l1_remove_role_id BIGINT;
ALTER TABLE onboarding_forum_configs ADD COLUMN IF NOT EXISTS l2_remove_role_id BIGINT;
ALTER TABLE onboarding_forum_configs ADD COLUMN IF NOT EXISTS l1_duration_mins INTEGER NOT NULL DEFAULT 10080;
ALTER TABLE onboarding_forum_configs ADD COLUMN IF NOT EXISTS l2_duration_mins INTEGER NOT NULL DEFAULT 10080;
