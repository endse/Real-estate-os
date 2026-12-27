-- Local development only. The app connects as app_user, which owns nothing and cannot bypass
-- row-level security. Production must create this role with its own password.
CREATE ROLE app_user LOGIN PASSWORD 'local-dev-only' NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE;
CREATE DATABASE realestate_test OWNER realestate_owner;
