-- 回滚 016。仅当现有记录全部小于 2147483648 时才能退回 integer；
-- 否则保留 bigint，避免截断审计数据。
BEGIN;
DO $$
DECLARE oversized bigint;
BEGIN
  SELECT coalesce(max(bytes), 0) INTO oversized FROM public.transfer_events;
  IF oversized > 2147483647 THEN
    RAISE EXCEPTION 'transfer_events 存在超过 integer 的记录（%），拒绝回滚到 integer', oversized;
  END IF;
  ALTER TABLE public.transfer_events ALTER COLUMN bytes TYPE integer;
END $$;
COMMIT;
