BEGIN;
CREATE TABLE IF NOT EXISTS dl_hidden(rid text primary key,job text);
CREATE OR REPLACE VIEW live_datasets AS SELECT * FROM datasets d WHERE NOT EXISTS(select from dl_hidden where rid=d.id);
CREATE OR REPLACE VIEW live_files AS SELECT * FROM files f WHERE NOT EXISTS(select from dl_hidden where rid=f.dataset_id);
CREATE OR REPLACE VIEW live_versions AS SELECT * FROM versions v WHERE NOT EXISTS(select from dl_hidden where rid=v.dataset_id);
CREATE OR REPLACE VIEW live_terms AS SELECT * FROM entity_terms t WHERE NOT EXISTS(select from dl_hidden h join files f on h.rid=f.dataset_id where f.id=t.file_id);
CREATE TABLE IF NOT EXISTS dl_receipts(job text,revision integer,action text,actor text,reason text,result jsonb,created_at timestamptz default now(),synced boolean default false,primary key(job,revision));
CREATE INDEX IF NOT EXISTS dl_unsynced ON dl_receipts(created_at) WHERE NOT synced;
COMMIT;
