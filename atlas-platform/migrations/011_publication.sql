BEGIN;
ALTER TABLE users ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 1;
ALTER TABLE transfer_jobs ADD COLUMN IF NOT EXISTS revision integer NOT NULL DEFAULT 1,
 ADD COLUMN IF NOT EXISTS submitted_at timestamptz;
CREATE TABLE IF NOT EXISTS dl_grants(user_id text,module text,prior text,applied text,primary key(user_id,module));
CREATE TABLE IF NOT EXISTS dl_migration(id int primary key,stamp timestamptz default now());
WITH plan AS (
 SELECT u.id,m.module,r.role,CASE
 WHEN a.approved=false AND EXISTS(select from access_changes where user_id=u.id and operation='access') THEN 'none'
 WHEN a.approved AND NOT a.allow_upload AND r.role='contributor' THEN 'viewer'
 WHEN coalesce(r.role,'viewer')='viewer' AND NOT EXISTS(select from access_changes where user_id=u.id and operation=m.module)
 AND ((a.approved=false AND NOT a.allow_upload AND u.legacy_id is null) OR (a.approved AND a.allow_upload) OR (a.user_id is null AND u.legacy_id is not null AND NOT EXISTS(select from access_changes where user_id=u.id))) THEN 'contributor'
 ELSE r.role END AS wanted
 FROM users u CROSS JOIN (values('literature'),('polymer'),('bench')) m(module) LEFT JOIN account_access a ON a.user_id=u.id LEFT JOIN user_module_roles r ON r.user_id=u.id AND r.module=m.module
 WHERE u.is_active AND u.role='member' AND NOT EXISTS(select from dl_migration where id=11))
INSERT INTO dl_grants SELECT * FROM plan WHERE role IS DISTINCT FROM wanted ON CONFLICT DO NOTHING;
UPDATE user_module_roles r SET role=g.applied FROM dl_grants g WHERE r.module=g.module and r.user_id=g.user_id and not exists(select from dl_migration where id=11);
INSERT INTO user_module_roles(id,user_id,module,role) SELECT md5(user_id||module),user_id,module,applied FROM dl_grants WHERE prior IS NULL and not exists(select from dl_migration where id=11);
INSERT INTO dl_migration(id) VALUES(11) ON CONFLICT DO NOTHING;
CREATE TABLE IF NOT EXISTS dl_events(id bigserial primary key,job text references transfer_jobs(id),actor text references users(id),action text,revision int,reason text,stamp timestamptz default now(),snapshot jsonb,unique(job,revision));
CREATE TABLE IF NOT EXISTS dl_batches(id text primary key,actor text references users(id),payload jsonb,results jsonb default '[]',done boolean default false,created_at timestamptz default now());
CREATE INDEX IF NOT EXISTS dl_queue ON dl_batches(created_at) WHERE NOT done;
CREATE INDEX IF NOT EXISTS dl_owner ON transfer_jobs(owner_id,module,state,updated_at desc) where kind='upload';
CREATE INDEX IF NOT EXISTS dl_review ON transfer_jobs(module,state,submitted_at desc) where kind='upload';
CREATE INDEX IF NOT EXISTS dl_resource ON transfer_jobs(module,(result->>'resource_id')) where kind='upload';
CREATE TABLE IF NOT EXISTS dl_hidden(module text,rid text,job text,primary key(module,rid));
CREATE OR REPLACE VIEW atlas_literature.live_papers AS SELECT * FROM atlas_literature.papers p WHERE NOT EXISTS(select from dl_hidden where module='literature' and rid=p.id);
CREATE TABLE IF NOT EXISTS dl_prior_files(fid text primary key, replaced_by text references transfer_jobs(id)); CREATE OR REPLACE VIEW atlas_literature.live_files AS SELECT * FROM atlas_literature.files f WHERE NOT EXISTS(select from dl_prior_files where fid=f.id) AND NOT EXISTS(select from dl_hidden where module='literature' and rid=f.paper_id);
DO $$ DECLARE t text; BEGIN FOREACH t IN ARRAY ARRAY['datasets','questions','scores','results','answers'] LOOP
 EXECUTE format('CREATE OR REPLACE VIEW atlas_bench.live_%I AS SELECT * FROM atlas_bench.%I x WHERE NOT EXISTS(select from dl_hidden where module=''bench'' and rid=x.%I)',t,t,case when t='datasets' then 'id' else 'dataset_id' end);
END LOOP; END $$;
COMMIT;
