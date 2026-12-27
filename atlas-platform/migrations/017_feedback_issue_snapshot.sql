BEGIN;
SET LOCAL search_path=public;

-- v0.6.2 keeps the original feedback and worker tables. These columns are the
-- platform-side snapshot written by a controlled agent after it creates or
-- checks an Issue. No GitHub comments are mirrored here.
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS github_repo text;
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS github_issue_number bigint;
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS github_issue_url text;
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS github_state text;
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS stage text NOT NULL DEFAULT 'discussion';
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS resolution text NOT NULL DEFAULT 'unknown';
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS resolution_summary text NOT NULL DEFAULT '';
ALTER TABLE feedback ADD COLUMN IF NOT EXISTS last_synced_at timestamptz;

CREATE INDEX IF NOT EXISTS feedback_github_issue_url_idx
  ON feedback(github_issue_url) WHERE github_issue_url IS NOT NULL;
CREATE INDEX IF NOT EXISTS feedback_stage_updated
  ON feedback(stage, updated_at DESC);

COMMIT;
