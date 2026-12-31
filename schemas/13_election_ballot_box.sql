ALTER TABLE elections ADD COLUMN IF NOT EXISTS max_votes INT NOT NULL DEFAULT 1;
ALTER TABLE elections ADD COLUMN IF NOT EXISTS roster_message_id BIGINT;
ALTER TABLE elections ADD COLUMN IF NOT EXISTS panel_message_id BIGINT;
ALTER TABLE election_candidates ADD COLUMN IF NOT EXISTS candidate_number INT;
ALTER TABLE election_candidates ADD COLUMN IF NOT EXISTS manifesto TEXT;
ALTER TABLE election_ballots ADD COLUMN IF NOT EXISTS voter_hash TEXT;
