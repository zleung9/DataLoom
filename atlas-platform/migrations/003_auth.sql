ALTER TABLE public.users
    ADD COLUMN IF NOT EXISTS must_change_passphrase boolean NOT NULL DEFAULT false;
ALTER TABLE public.users
    ADD COLUMN IF NOT EXISTS legacy_id varchar(120) UNIQUE;

CREATE TABLE IF NOT EXISTS public.user_module_roles (
    id varchar(32) PRIMARY KEY,
    user_id varchar(32) NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    module varchar(32) NOT NULL,
    role varchar(32) NOT NULL DEFAULT 'viewer',
    UNIQUE (user_id, module)
);
