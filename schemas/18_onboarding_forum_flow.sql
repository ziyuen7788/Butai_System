CREATE TABLE IF NOT EXISTS onboarding_forum_configs (
    guild_id BIGINT PRIMARY KEY,
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    temp_role_id BIGINT,
    reviewer_role_id BIGINT,
    l1_forum_id BIGINT,
    l1_role_id BIGINT,
    l1_target_votes INTEGER NOT NULL DEFAULT 1,
    l1_duration_hours INTEGER NOT NULL DEFAULT 168,
    l2_forum_id BIGINT,
    l2_role_id BIGINT,
    l2_target_votes INTEGER NOT NULL DEFAULT 3,
    l2_duration_hours INTEGER NOT NULL DEFAULT 168,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS onboarding_forum_apps (
    id SERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    thread_id BIGINT NOT NULL UNIQUE,
    panel_message_id BIGINT,
    applicant_id BIGINT NOT NULL,
    level INTEGER NOT NULL,
    original_title TEXT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
    yes_voters JSONB NOT NULL DEFAULT '[]'::jsonb,
    no_voters JSONB NOT NULL DEFAULT '[]'::jsonb,
    deadline_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
