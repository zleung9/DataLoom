CREATE TABLE IF NOT EXISTS public.bench_submissions (
    id varchar(32) PRIMARY KEY,
    user_id varchar(32) NOT NULL REFERENCES public.users(id),
    dataset_id text NOT NULL,
    question_id text NOT NULL,
    model_id text NOT NULL,
    payload text NOT NULL DEFAULT '{}',
    schema_version varchar(40) NOT NULL,
    idempotency_key varchar(200) NOT NULL,
    request_id varchar(80) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_id, idempotency_key)
);
