CREATE TABLE IF NOT EXISTS channel_mod_configs (
    guild_id BIGINT PRIMARY KEY,
    backup_channel_id BIGINT,
    updated_by BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
