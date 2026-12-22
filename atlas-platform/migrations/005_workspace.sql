ALTER TABLE atlas_bench.questions ADD COLUMN IF NOT EXISTS position integer;
ALTER TABLE atlas_bench.questions ADD COLUMN IF NOT EXISTS review_criteria text;
CREATE TABLE IF NOT EXISTS atlas_bench.board_results(
 source_id text PRIMARY KEY, received_at timestamptz NOT NULL,
 dataset_id text NOT NULL, question_id text NOT NULL, model_id text NOT NULL,
 answer text, reasoning text, verdict text, score text, basis text, version text,
 FOREIGN KEY(dataset_id,question_id) REFERENCES atlas_bench.questions,
 FOREIGN KEY(dataset_id,model_id) REFERENCES atlas_bench.scores
);
CREATE INDEX IF NOT EXISTS board_latest ON atlas_bench.board_results(dataset_id, question_id,model_id,received_at DESC,source_id DESC);
CREATE OR REPLACE VIEW atlas_bench.results AS
 SELECT DISTINCT ON(dataset_id,question_id,model_id) dataset_id,question_id,model_id,answer,reasoning,verdict,score,basis,version,source_id
 FROM (
 SELECT dataset_id,question_id,model_id,answer,reasoning,verdict,score,basis,version,source_id,received_at FROM atlas_bench.board_results
 UNION ALL SELECT dataset_id,question_id,model_id,answer,reasoning,verdict,score,basis,version,NULL,NULL FROM atlas_bench.answers
 ) r ORDER BY dataset_id,question_id,model_id,received_at DESC NULLS LAST,source_id DESC;
CREATE UNIQUE INDEX IF NOT EXISTS bench_user_request ON public.bench_submissions(user_id,idempotency_key);
ALTER TABLE public.transfer_events ALTER COLUMN api_key_id DROP NOT NULL, ALTER COLUMN user_id DROP NOT NULL,
 ADD COLUMN IF NOT EXISTS external_id text, ADD COLUMN IF NOT EXISTS version text;
CREATE INDEX IF NOT EXISTS transfer_by_user ON public.transfer_events(user_id, started_at DESC);
CREATE INDEX IF NOT EXISTS paper_file_idx ON atlas_literature.files(paper_id);
INSERT INTO atlas_literature.files(id,paper_id,object_key,media_type,sha256)
 SELECT 'pdf-'||id,id,metadata->>'pdf_sha256'||'/paper.pdf','application/pdf',metadata->>'pdf_sha256'
 FROM atlas_literature.papers WHERE metadata->>'pdf_sha256' ~ '^[0-9a-f]{64}$' ON CONFLICT DO NOTHING;
INSERT INTO atlas_literature.files(id,paper_id,object_key,media_type)
 SELECT 'md-'||id,id,metadata->>'pdf_sha256'||'/article.md','text/markdown'
 FROM atlas_literature.papers WHERE metadata->>'has_md'='true' AND metadata->>'pdf_sha256' ~ '^[0-9a-f]{64}$' ON CONFLICT DO NOTHING;
