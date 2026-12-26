-- 016: export audit bytes must hold archives larger than 2 GiB.
-- The ORM already declares BigInteger; older databases still have integer.
BEGIN;
ALTER TABLE public.transfer_events ALTER COLUMN bytes TYPE bigint;
COMMIT;
