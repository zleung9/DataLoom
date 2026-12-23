BEGIN;
UPDATE user_module_roles r SET role=g.prior FROM dl_grants g,users u WHERE r.module=g.module and r.user_id=g.user_id and r.role=g.applied and g.prior is not null and u.id=r.user_id and u.revision=1;
DELETE FROM user_module_roles r USING dl_grants g,users u WHERE r.module=g.module and r.user_id=g.user_id and r.role=g.applied and g.prior is null and u.id=r.user_id and u.revision=1;
DELETE FROM dl_migration WHERE id=11;
DELETE FROM dl_grants;
COMMIT;
