CREATE TABLE IF NOT EXISTS forum_poll_configs (
    forum_channel_id BIGINT PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    notify_mode VARCHAR(20) NOT NULL DEFAULT 'none', -- 'dm' | 'channel' | 'none'
    notify_channel_id BIGINT,
    notify_role_id BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS forum_polls (
    thread_id BIGINT PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL,
    title TEXT NOT NULL,
    is_closed BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS forum_poll_votes (
    thread_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    choice VARCHAR(16) NOT NULL, -- 'SUPPORT' | 'OPPOSE' | 'ABSTAIN'
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (thread_id, user_id)
);

CREATE TABLE IF NOT EXISTS poll_dm_queue (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    thread_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    thread_title TEXT NOT NULL,
    jump_url TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
