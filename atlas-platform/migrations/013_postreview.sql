-- 数据集直发后的事后审核记录。只新增表与索引，不改现有表结构。
BEGIN;
CREATE TABLE IF NOT EXISTS dl_postreview(
  job text PRIMARY KEY REFERENCES transfer_jobs(id),
  module text NOT NULL,
  status text NOT NULL DEFAULT 'pending',
  actor text REFERENCES users(id),
  reason text DEFAULT '',
  stamp timestamptz DEFAULT now()
);
CREATE INDEX IF NOT EXISTS dl_postreview_open
  ON dl_postreview(module, status, stamp DESC);
COMMIT;
