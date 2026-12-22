-- In 0.3 web keys had exactly one transfer scope and a ten-minute TTL.
-- Personal lifetimes were integral days or unlimited. Never alter credentials.
BEGIN;
SET LOCAL lock_timeout = '5s';
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS purpose varchar(16);
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS ciphertext text;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS key_version varchar(40);
UPDATE api_keys SET purpose = CASE
  WHEN expires_at-created_at BETWEEN interval '590 seconds' AND interval '600 seconds'
   AND jsonb_array_length(scopes_json::jsonb)=1
   AND (scopes_json::jsonb->>0) ~ '^(polymer|bench|literature):(download|upload)$'
  THEN 'temporary' ELSE 'personal' END
WHERE purpose IS NULL;
ALTER TABLE api_keys ALTER COLUMN purpose SET DEFAULT 'personal';
ALTER TABLE api_keys ALTER COLUMN purpose SET NOT NULL;
CREATE TABLE IF NOT EXISTS key_events(
  id varchar(32) PRIMARY KEY,
  user_id varchar(32) NOT NULL REFERENCES users(id),
  key_id varchar(32) NOT NULL REFERENCES api_keys(id),
  operation varchar(16) NOT NULL,
  created_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_key_events_key_id ON key_events(key_id);
COMMIT;
