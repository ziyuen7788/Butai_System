CREATE TABLE IF NOT EXISTS welcome_configs (
    guild_id BIGINT PRIMARY KEY,
    channel_id BIGINT NOT NULL,
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS welcome_messages (
    message_id BIGINT PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    channel_id BIGINT NOT NULL,
    target_user_id BIGINT NOT NULL,
    greeted_users JSONB NOT NULL DEFAULT '[]'::jsonb,
    expires_at TIMESTAMPTZ NOT NULL,
    button_removed BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_welcome_expiry ON welcome_messages (expires_at) WHERE button_removed = FALSE;
