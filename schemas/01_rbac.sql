CREATE TABLE IF NOT EXISTS rbac_permissions (
    id SERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    role_id BIGINT NOT NULL,
    command_name VARCHAR(64) NOT NULL,
    status VARCHAR(20) NOT NULL DEFAULT 'PENDING',
    proposed_by BIGINT NOT NULL,
    approved_by BIGINT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (guild_id, role_id, command_name)
);

CREATE INDEX IF NOT EXISTS idx_rbac_active_lookup 
ON rbac_permissions (guild_id, command_name) WHERE status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS rbac_audit_logs (
    id BIGSERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    action VARCHAR(32) NOT NULL,
    role_id BIGINT NOT NULL,
    command_name VARCHAR(64) NOT NULL,
    operator_id BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
