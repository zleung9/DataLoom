-- Reference migration for PostgreSQL deployments.
-- The API also calls SQLAlchemy metadata.create_all for the bootstrap slice.
CREATE SCHEMA IF NOT EXISTS atlas_core;
CREATE SCHEMA IF NOT EXISTS atlas_polymer;
CREATE SCHEMA IF NOT EXISTS atlas_literature;
CREATE SCHEMA IF NOT EXISTS atlas_bench;

-- Module tables remain in their own schemas. Cross-module links are stored in
-- atlas_core and use stable IDs instead of cross-database foreign keys.
CREATE TABLE IF NOT EXISTS atlas_core.entity_links (
    id uuid PRIMARY KEY,
    source_module text NOT NULL,
    source_type text NOT NULL,
    source_id text NOT NULL,
    relation text NOT NULL,
    target_module text NOT NULL,
    target_type text NOT NULL,
    target_id text NOT NULL,
    created_by text,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (source_module, source_type, source_id, relation, target_module, target_type, target_id)
);

CREATE TABLE IF NOT EXISTS atlas_core.outbox_events (
    id uuid PRIMARY KEY,
    topic text NOT NULL,
    aggregate_type text NOT NULL,
    aggregate_id text NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz
);
