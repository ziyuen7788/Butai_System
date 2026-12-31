CREATE TABLE IF NOT EXISTS featured_exclusions (
    guild_id BIGINT NOT NULL,
    thread_id BIGINT NOT NULL,
    excluded_by BIGINT NOT NULL,
    reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (guild_id, thread_id)
);
