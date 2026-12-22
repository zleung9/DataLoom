-- Absence of a policy preserves the access of a pre-migration account.
CREATE TABLE IF NOT EXISTS account_access (
    user_id varchar(32) PRIMARY KEY REFERENCES users(id),
    approved boolean NOT NULL,
    allow_upload boolean NOT NULL
);
CREATE TABLE IF NOT EXISTS access_changes (
    id varchar(32) PRIMARY KEY,
    actor_id varchar(32) NOT NULL REFERENCES users(id),
    user_id varchar(32) NOT NULL REFERENCES users(id),
    operation varchar(32) NOT NULL,
    previous text NOT NULL,
    updated text NOT NULL,
    created_at timestamptz NOT NULL
);
