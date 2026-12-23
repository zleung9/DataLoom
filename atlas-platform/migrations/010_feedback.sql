BEGIN; SET LOCAL search_path=public;
CREATE TABLE feedback (
 id bigserial PRIMARY KEY, owner_id varchar(32) NOT NULL REFERENCES users(id), nonce uuid NOT NULL,
 title text NOT NULL, description text NOT NULL, category text NOT NULL, module text NOT NULL, page_type text NOT NULL,
 steps text NOT NULL, expected text NOT NULL, priority text NOT NULL DEFAULT '普通',
 status text NOT NULL DEFAULT '待处理' CHECK(status IN ('待处理','处理中','待补充','已采纳','已解决','不采纳','已合并')),
 version integer NOT NULL DEFAULT 1, draft jsonb, marker uuid NOT NULL DEFAULT gen_random_uuid(),
 merged_into bigint REFERENCES feedback(id), job_id bigint, review boolean NOT NULL DEFAULT false,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), UNIQUE(owner_id,nonce));
CREATE TABLE feedback_events (
 id bigserial PRIMARY KEY, fid bigint NOT NULL REFERENCES feedback(id), actor varchar(32) REFERENCES users(id),
 kind text NOT NULL, internal boolean NOT NULL DEFAULT false, message text NOT NULL, before_status text, after_status text,
 nonce uuid, created_at timestamptz NOT NULL DEFAULT clock_timestamp(), UNIQUE(fid,actor,nonce));
CREATE TABLE feedback_reads (fid bigint REFERENCES feedback(id), reader varchar(32) REFERENCES users(id), cursor_id bigint NOT NULL, PRIMARY KEY(fid,reader));
CREATE TABLE feedback_github_jobs (
 id bigserial PRIMARY KEY, repo bigint NOT NULL, source bigint REFERENCES feedback(id), approval bigint REFERENCES feedback_events(id),
 approver varchar(32) NOT NULL REFERENCES users(id), snapshot jsonb, draft_version int, marker uuid UNIQUE,
 phase text NOT NULL CHECK(phase IN ('create','sending','check','poll')), error text, attempts int NOT NULL DEFAULT 0,
 due timestamptz DEFAULT now(), lease uuid, lease_until timestamptz,
 number bigint, issue_id bigint, url text, remote text, reason text, synced_at timestamptz, etag text,
 UNIQUE(repo,source), UNIQUE(repo,number));
ALTER TABLE feedback ADD FOREIGN KEY(job_id) REFERENCES feedback_github_jobs(id);
CREATE INDEX feedback_owner ON feedback(owner_id,updated_at DESC);
CREATE INDEX feedback_queue ON feedback(status,updated_at);
CREATE INDEX feedback_job ON feedback(job_id);
CREATE INDEX feedback_stream ON feedback_events(fid,id);
CREATE INDEX feedback_due ON feedback_github_jobs(due) WHERE due IS NOT NULL;
COMMIT;
