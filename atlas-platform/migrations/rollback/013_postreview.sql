-- 回滚 013。回滚前先导出 dl_postreview；仅删除本迁移新增的表与索引。
BEGIN;
DROP INDEX IF EXISTS dl_postreview_open;
DROP TABLE IF EXISTS dl_postreview;
COMMIT;
