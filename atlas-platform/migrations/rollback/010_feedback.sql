BEGIN; SET LOCAL search_path=public;
LOCK TABLE feedback IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN IF EXISTS(SELECT FROM feedback) THEN RAISE EXCEPTION 'Preserve feedback and jobs'; END IF; END $$;
DROP TABLE feedback_reads,feedback_events,feedback,feedback_github_jobs;
COMMIT;
