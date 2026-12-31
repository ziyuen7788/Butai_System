CREATE TABLE IF NOT EXISTS sticky_role_configs (
    guild_id BIGINT PRIMARY KEY,
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS member_sticky_roles (
    guild_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    role_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (guild_id, user_id)
);
