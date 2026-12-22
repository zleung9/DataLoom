-- atlas_core, after 005. Additive, rerunnable.
BEGIN;
ALTER TABLE public.transfer_events ADD COLUMN IF NOT EXISTS chunk_file text, ADD COLUMN IF NOT EXISTS chunk_offset bigint;
CREATE TABLE IF NOT EXISTS public.transfer_jobs (
 id text PRIMARY KEY, owner_id text NOT NULL REFERENCES public.users(id),
 module text NOT NULL, kind text NOT NULL, state text NOT NULL,
 idem text NOT NULL, fingerprint text NOT NULL, spec jsonb NOT NULL, result jsonb NOT NULL DEFAULT '{}',
 error text NOT NULL DEFAULT '', created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(owner_id,kind,idem)
);
CREATE INDEX IF NOT EXISTS transfer_job_queue ON public.transfer_jobs(state,updated_at);
ALTER TABLE atlas_literature.files ADD COLUMN IF NOT EXISTS filename text;
ALTER TABLE atlas_bench.datasets ADD COLUMN IF NOT EXISTS version text;
ALTER TABLE atlas_bench.questions ADD COLUMN IF NOT EXISTS source text;
CREATE TABLE IF NOT EXISTS atlas_bench.media(
 id text PRIMARY KEY, file_id text NOT NULL, mime text NOT NULL, size bigint NOT NULL
);
CREATE INDEX IF NOT EXISTS paper_digest ON atlas_literature.files(sha256);
COMMIT;
