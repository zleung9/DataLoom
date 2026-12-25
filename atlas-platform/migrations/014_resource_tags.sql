BEGIN;
CREATE TABLE IF NOT EXISTS dl_resource_tags(
  id text PRIMARY KEY,
  name text NOT NULL UNIQUE,
  module text NOT NULL DEFAULT 'literature',
  enabled boolean NOT NULL DEFAULT true,
  created_by text REFERENCES users(id),
  created_at timestamptz DEFAULT now(),
  sort int NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS dl_resource_tags_list ON dl_resource_tags(module, enabled, sort);
INSERT INTO dl_resource_tags(id,name,module,enabled,sort) VALUES
  ('tag-polymer','高分子','literature',true,1),
  ('tag-llm','大语言模型','literature',true,2),
  ('tag-single-molecule','单分子','literature',true,3),
  ('tag-molecular-sieve','分子筛','literature',true,4),
  ('tag-battery','电池','literature',true,5),
  ('tag-silicon-polymer','硅基高分子','literature',true,6),
  ('tag-other','其它','literature',true,7)
ON CONFLICT (name) DO NOTHING;
COMMIT;
