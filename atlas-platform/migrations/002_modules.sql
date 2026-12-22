-- First landing tables for the three business modules. The original source
-- schemas remain available in components/ while each module is adapted.
CREATE TABLE IF NOT EXISTS atlas_polymer.datasets (
    id text PRIMARY KEY,
    slug text NOT NULL UNIQUE,
    name text NOT NULL,
    description text NOT NULL DEFAULT '',
    status text NOT NULL DEFAULT 'metadata_only',
    owner_id text,
    source_url text NOT NULL DEFAULT '',
    license text NOT NULL DEFAULT '',
    version text NOT NULL DEFAULT '0',
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS atlas_polymer.files (
    id text PRIMARY KEY,
    dataset_id text NOT NULL REFERENCES atlas_polymer.datasets(id),
    path text NOT NULL,
    object_key text NOT NULL UNIQUE,
    size bigint NOT NULL DEFAULT 0,
    sha256 text,
    media_type text NOT NULL DEFAULT 'application/octet-stream',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (dataset_id, path)
);

CREATE TABLE IF NOT EXISTS atlas_literature.papers (
    id text PRIMARY KEY,
    doi text,
    title text NOT NULL DEFAULT '',
    abstract text NOT NULL DEFAULT '',
    authors jsonb NOT NULL DEFAULT '[]'::jsonb,
    source text NOT NULL DEFAULT '',
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS atlas_literature.files (
    id text PRIMARY KEY,
    paper_id text NOT NULL REFERENCES atlas_literature.papers(id),
    object_key text NOT NULL UNIQUE,
    media_type text NOT NULL DEFAULT 'application/pdf',
    size bigint NOT NULL DEFAULT 0,
    sha256 text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS literature_papers_doi_idx ON atlas_literature.papers(doi);

CREATE TABLE IF NOT EXISTS atlas_bench.datasets (
    id text PRIMARY KEY,
    name text NOT NULL,
    metric text,
    description text NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS atlas_bench.questions (
    dataset_id text NOT NULL REFERENCES atlas_bench.datasets(id),
    question_id text NOT NULL,
    title text,
    prompt text,
    reference text,
    solution text,
    assets jsonb NOT NULL DEFAULT '[]'::jsonb,
    category text,
    PRIMARY KEY (dataset_id, question_id)
);

CREATE TABLE IF NOT EXISTS atlas_bench.scores (
    dataset_id text NOT NULL REFERENCES atlas_bench.datasets(id),
    model_id text NOT NULL,
    primary_score text,
    secondary_score text,
    sort_value double precision,
    version text,
    PRIMARY KEY (dataset_id, model_id)
);

CREATE TABLE IF NOT EXISTS atlas_bench.answers (
    dataset_id text NOT NULL,
    question_id text NOT NULL,
    model_id text NOT NULL,
    answer text,
    reasoning text,
    verdict text,
    score text,
    basis text,
    version text,
    PRIMARY KEY (dataset_id, question_id, model_id),
    FOREIGN KEY (dataset_id, question_id) REFERENCES atlas_bench.questions(dataset_id, question_id),
    FOREIGN KEY (dataset_id, model_id) REFERENCES atlas_bench.scores(dataset_id, model_id)
);

CREATE INDEX IF NOT EXISTS bench_answers_filter
    ON atlas_bench.answers(dataset_id, model_id, verdict, question_id);
