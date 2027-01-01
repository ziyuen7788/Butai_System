CREATE TABLE IF NOT EXISTS onboarding_configs (
    guild_id BIGINT PRIMARY KEY,
    is_enabled BOOLEAN NOT NULL DEFAULT FALSE,
    temp_role_id BIGINT,
    reviewer_role_id BIGINT,
    guide_channel_id BIGINT,
    level1_role_id BIGINT,
    level1_mode VARCHAR(16) NOT NULL DEFAULT 'APPROVE',
    level1_target_votes INTEGER NOT NULL DEFAULT 3,
    level1_duration_mins INTEGER NOT NULL DEFAULT 1440,
    level2_role_id BIGINT,
    level2_mode VARCHAR(16) NOT NULL DEFAULT 'VOTE',
    level2_target_votes INTEGER NOT NULL DEFAULT 5,
    level2_duration_mins INTEGER NOT NULL DEFAULT 1440,
    level3_role_id BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS onboarding_tickets (
    id SERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    applicant_id BIGINT NOT NULL,
    channel_id BIGINT NOT NULL,
    panel_message_id BIGINT,
    target_level INTEGER NOT NULL DEFAULT 1,
    status VARCHAR(16) NOT NULL DEFAULT 'OPEN',
    yes_voters JSONB NOT NULL DEFAULT '[]'::jsonb,
    no_voters JSONB NOT NULL DEFAULT '[]'::jsonb,
    deadline_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
