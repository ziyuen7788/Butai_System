ALTER TABLE elections ALTER COLUMN channel_id DROP NOT NULL;
ALTER TABLE elections ADD COLUMN IF NOT EXISTS ballot_forum_id BIGINT;
ALTER TABLE elections ADD COLUMN IF NOT EXISTS ballot_thread_title TEXT;
