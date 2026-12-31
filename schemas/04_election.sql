CREATE TABLE IF NOT EXISTS elections (
    id SERIAL PRIMARY KEY,
    guild_id BIGINT NOT NULL,
    title TEXT NOT NULL,
    elector_number INTEGER NOT NULL DEFAULT 1,
    channel_id BIGINT NOT NULL,
    original_channel_name TEXT NOT NULL,
    winner_role_id BIGINT NOT NULL,
    remove_role_id BIGINT,
    status VARCHAR(20) NOT NULL DEFAULT 'DRAFT', -- 'DRAFT' | 'ACTIVE' | 'ARCHIVED'
    created_by BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS election_candidates (
    election_id INTEGER NOT NULL REFERENCES elections(id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL,
    manifesto TEXT,
    registered_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (election_id, user_id)
);

-- 選民投票資格與防重覆紀錄表（與選票內容分離以保障匿名性）
CREATE TABLE IF NOT EXISTS election_voter_records (
    election_id INTEGER NOT NULL REFERENCES elections(id) ON DELETE CASCADE,
    voter_id BIGINT NOT NULL,
    voted_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (election_id, voter_id)
);

-- 匿名選票內容表（不儲存 voter_id）
CREATE TABLE IF NOT EXISTS election_ballots (
    id BIGSERIAL PRIMARY KEY,
    election_id INTEGER NOT NULL REFERENCES elections(id) ON DELETE CASCADE,
    candidate_id BIGINT NOT NULL,
    cast_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
