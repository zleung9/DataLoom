-- Branch C: online bibliographic enrichment (Plan v1.1).
-- Adds queue, cache, audit and configuration tables only. Existing tables and
-- columns are untouched, so an older image stays readable after the upgrade.
BEGIN;

CREATE TABLE IF NOT EXISTS dl_meta_queue(
  job text PRIMARY KEY REFERENCES transfer_jobs(id) ON DELETE CASCADE,
  paper_id text NOT NULL,
  stage text NOT NULL DEFAULT 'pending', -- pending/running/done/failed/skipped
  attempts int NOT NULL DEFAULT 0,
  next_at timestamptz DEFAULT now(),
  last_error text DEFAULT '',
  created_at timestamptz DEFAULT now()
);
CREATE INDEX IF NOT EXISTS dl_meta_queue_due
  ON dl_meta_queue(next_at) WHERE stage IN ('pending','failed','running');

CREATE TABLE IF NOT EXISTS dl_meta_cache(
  key text PRIMARY KEY, -- 'doi:<sha256>' | 'arxiv:<id>' | 'bib:<sha256>'
  source text NOT NULL,
  payload jsonb NOT NULL,
  hit boolean NOT NULL DEFAULT false,
  fetched_at timestamptz DEFAULT now(),
  expires_at timestamptz NOT NULL
);

CREATE TABLE IF NOT EXISTS dl_meta_audit(
  id bigserial PRIMARY KEY,
  job text REFERENCES transfer_jobs(id),
  paper_id text,
  host text NOT NULL,
  query_type text NOT NULL,
  status text NOT NULL,
  duration_ms int,
  query_hash text,
  detail text DEFAULT '',
  stamp timestamptz DEFAULT now()
);
CREATE INDEX IF NOT EXISTS dl_meta_audit_recent ON dl_meta_audit(stamp DESC);

CREATE TABLE IF NOT EXISTS dl_flags(
  key text PRIMARY KEY,
  value text NOT NULL,
  updated_by text REFERENCES users(id),
  updated_at timestamptz DEFAULT now()
);

INSERT INTO dl_flags(key,value) VALUES
  ('metadata.resolve.level','0'),
  ('metadata.resolve.mailto',''),
  ('metadata.match.threshold','0.92')
ON CONFLICT (key) DO NOTHING;

COMMIT;
