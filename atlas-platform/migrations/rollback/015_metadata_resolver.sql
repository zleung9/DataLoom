-- Roll back branch C. Export dl_meta_audit before running: dropping tables
-- removes audit history. Enriched bibliographic fields stay in papers.metadata
-- and remain readable after the code rolls back.
BEGIN;
DROP TABLE IF EXISTS dl_meta_audit;
DROP TABLE IF EXISTS dl_meta_cache;
DROP TABLE IF EXISTS dl_meta_queue;
DROP TABLE IF EXISTS dl_flags;
COMMIT;
