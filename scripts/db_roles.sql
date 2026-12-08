-- scripts/db_roles.sql
-- Run once per database as a superuser (or the host's admin user), after the first
-- `flask db upgrade` run by kadabu_migrate. Replace the passwords.
--
-- kadabu_migrate owns the schema and runs migrations (DATABASE_MIGRATE_URL).
-- kadabu_app is what the API runs as (DATABASE_URL): no DDL, and no UPDATE/DELETE
-- on the append-only tables. A trigger also blocks UPDATE/DELETE for everyone.

CREATE ROLE kadabu_migrate LOGIN PASSWORD 'change-me';
CREATE ROLE kadabu_app LOGIN PASSWORD 'change-me';

GRANT CONNECT ON DATABASE kadabu TO kadabu_app;
GRANT USAGE ON SCHEMA public TO kadabu_app;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;

GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO kadabu_app;
REVOKE UPDATE, DELETE, TRUNCATE ON audit_log, order_events, stock_movements, sale_payments FROM kadabu_app;
REVOKE ALL ON alembic_version FROM kadabu_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO kadabu_app;

-- Tables added by later migrations get the same rights. Re-check append-only tables after each migration.
ALTER DEFAULT PRIVILEGES FOR ROLE kadabu_migrate IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO kadabu_app;
ALTER DEFAULT PRIVILEGES FOR ROLE kadabu_migrate IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO kadabu_app;

-- Stop a stuck query or lock wait from holding a worker (also set by the app per connection).
ALTER ROLE kadabu_app SET statement_timeout = '15s';
ALTER ROLE kadabu_app SET lock_timeout = '5s';
