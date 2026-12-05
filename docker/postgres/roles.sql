-- BondCore least-privilege roles. Run as a superuser (the cluster's bootstrap role) with psql:
--
--   BONDCORE_DB_NAME=bondcore BONDCORE_MIGRATOR_PASSWORD=... BONDCORE_APP_PASSWORD=... \
--     psql -h HOST -U SUPERUSER -d postgres -f docker/postgres/roles.sql
--
-- Passwords are read from the environment with \getenv, so they never appear on a command
-- line or in this file. Safe to run again: roles are created once and their attributes and
-- passwords reset on every run.
--
--   bondcore_migrator  owns the database and every BondCore object; used only by Alembic.
--   bondcore_app       runtime role for the API, CLI ingestion and seeding. No DDL, no
--                      ownership, no role or database creation. Table privileges are granted
--                      by the migration step itself (src/bondcore/db/privileges.py), so a
--                      table created by a later migration is covered as soon as it exists.

\set ON_ERROR_STOP on
\getenv dbname BONDCORE_DB_NAME
\getenv migrator_password BONDCORE_MIGRATOR_PASSWORD
\getenv app_password BONDCORE_APP_PASSWORD

\if :{?dbname}
\else
  DO $$ BEGIN RAISE EXCEPTION 'BONDCORE_DB_NAME is not set'; END $$;
\endif
\if :{?migrator_password}
\else
  DO $$ BEGIN RAISE EXCEPTION 'BONDCORE_MIGRATOR_PASSWORD is not set'; END $$;
\endif
\if :{?app_password}
\else
  DO $$ BEGIN RAISE EXCEPTION 'BONDCORE_APP_PASSWORD is not set'; END $$;
\endif

SELECT length(:'migrator_password') >= 24 AND length(:'app_password') >= 24 AS passwords_ok \gset
\if :passwords_ok
\else
  DO $$ BEGIN RAISE EXCEPTION 'Role passwords must be at least 24 characters'; END $$;
\endif

-- roles -------------------------------------------------------------------------------------
SELECT 'CREATE ROLE bondcore_migrator'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bondcore_migrator') \gexec
SELECT 'CREATE ROLE bondcore_app'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bondcore_app') \gexec

SELECT format('ALTER ROLE bondcore_migrator WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
              'NOREPLICATION NOBYPASSRLS INHERIT CONNECTION LIMIT 5 PASSWORD %L', :'migrator_password') \gexec
SELECT format('ALTER ROLE bondcore_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE '
              'NOREPLICATION NOBYPASSRLS NOINHERIT CONNECTION LIMIT 60 PASSWORD %L', :'app_password') \gexec

-- a runaway query from the API cannot hold locks forever
ALTER ROLE bondcore_app SET statement_timeout = '120s';
ALTER ROLE bondcore_app SET idle_in_transaction_session_timeout = '60s';

-- database ----------------------------------------------------------------------------------
SELECT format('ALTER DATABASE %I OWNER TO bondcore_migrator', :'dbname') \gexec
SELECT format('REVOKE ALL ON DATABASE %I FROM PUBLIC', :'dbname') \gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO bondcore_app', :'dbname') \gexec

\connect :dbname

-- the public schema belongs to pg_database_owner (now bondcore_migrator); nobody else may create in it
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO bondcore_app;

-- objects created earlier by another role (for example the bootstrap superuser) move to the migrator.
-- ALTER TABLE also moves the sequences owned by the table's identity and serial columns.
SELECT format('ALTER TABLE public.%I OWNER TO bondcore_migrator', tablename)
FROM pg_tables WHERE schemaname = 'public' AND tableowner <> 'bondcore_migrator' \gexec
SELECT format('ALTER SEQUENCE public.%I OWNER TO bondcore_migrator', sequencename)
FROM pg_sequences WHERE schemaname = 'public' AND sequenceowner <> 'bondcore_migrator' \gexec
SELECT format('ALTER VIEW public.%I OWNER TO bondcore_migrator', viewname)
FROM pg_views WHERE schemaname = 'public' AND viewowner <> 'bondcore_migrator' \gexec

\echo 'BondCore roles ready. Run "bondcore migrate" with BONDCORE_MIGRATION_DATABASE_URL to apply table grants.'
