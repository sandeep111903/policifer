#!/bin/sh
set -eu

# Pre-provision extensions schema, pgvector, Keycloak DB, and least-privilege FDI roles.
# Runs once on fresh Postgres 16 container initialization.

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
  -- 1. Out-of-band extensions schema (Alembic 0001 only asserts vector exists)
  CREATE SCHEMA IF NOT EXISTS extensions;
  CREATE EXTENSION IF NOT EXISTS vector SCHEMA extensions;

  -- 2. Split PostgreSQL roles (DBA Panel Findings #1, #3, #4, #15)
  DO \$\$
  BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fdi_owner') THEN
      CREATE ROLE fdi_owner NOLOGIN NOINHERIT;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fdi_migrator') THEN
      CREATE ROLE fdi_migrator LOGIN PASSWORD '${FDI_MIGRATOR_PASS}' NOBYPASSRLS;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fdi_app_rw') THEN
      CREATE ROLE fdi_app_rw LOGIN PASSWORD '${FDI_APP_RW_PASS}' NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fdi_onboarding') THEN
      CREATE ROLE fdi_onboarding LOGIN PASSWORD '${FDI_ONBOARDING_PASS}' NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fdi_maintenance') THEN
      CREATE ROLE fdi_maintenance LOGIN PASSWORD '${FDI_MAINTENANCE_PASS}' NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fdi_backup') THEN
      CREATE ROLE fdi_backup LOGIN PASSWORD '${FDI_BACKUP_PASS}' BYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'fdi_keycloak') THEN
      CREATE ROLE fdi_keycloak LOGIN PASSWORD '${FDI_KEYCLOAK_DB_PASS}' NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
  END
  \$\$;

  GRANT fdi_owner TO fdi_migrator;

  -- 3. Pre-create schemas owned by NOLOGIN fdi_owner
  CREATE SCHEMA IF NOT EXISTS fdi_platform AUTHORIZATION fdi_owner;
  CREATE SCHEMA IF NOT EXISTS fdi_core AUTHORIZATION fdi_owner;

  REVOKE CREATE ON SCHEMA public FROM PUBLIC;
  REVOKE CREATE ON SCHEMA fdi_core FROM PUBLIC;
  REVOKE CREATE ON SCHEMA fdi_platform FROM PUBLIC;

  GRANT USAGE ON SCHEMA extensions TO fdi_owner, fdi_migrator, fdi_app_rw, fdi_onboarding, fdi_maintenance, fdi_backup;
  GRANT USAGE ON SCHEMA fdi_core TO fdi_app_rw, fdi_onboarding, fdi_maintenance, fdi_backup;
  GRANT USAGE ON SCHEMA fdi_platform TO fdi_app_rw, fdi_onboarding, fdi_backup;

  -- 4. Separate database for Keycloak
  SELECT 'CREATE DATABASE keycloak OWNER fdi_keycloak'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'keycloak')\gexec
EOSQL
