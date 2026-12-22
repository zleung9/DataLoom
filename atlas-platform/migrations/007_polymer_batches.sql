-- Run only on the unified platform's dedicated Polymer database.
CREATE TABLE IF NOT EXISTS portal_batches (
    id varchar(32) PRIMARY KEY,
    dataset_id varchar(64) NOT NULL REFERENCES datasets(id),
    base_version varchar(50) NOT NULL,
    owner_id varchar(32) NOT NULL,
    subset text NOT NULL,
    kind text NOT NULL,
    manifest jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    published_by varchar(32),
    published_version varchar(50),
    published_at timestamptz
);
CREATE INDEX IF NOT EXISTS portal_batches_dataset ON portal_batches(dataset_id, created_at DESC);
