#!/usr/bin/env bash
set -euo pipefail

: "${PGHOST:?PGHOST is required}"
: "${PGDATABASE:?PGDATABASE is required}"
: "${PGUSER:?PGUSER is required}"
: "${PGPASSWORD:?PGPASSWORD is required}"
: "${SPREADFINDER_DB_APP_USER:?SPREADFINDER_DB_APP_USER is required}"
: "${SPREADFINDER_DB_APP_PASSWORD:?SPREADFINDER_DB_APP_PASSWORD is required}"

if [[ ! "$SPREADFINDER_DB_APP_USER" =~ ^[a-z_][a-z0-9_]{0,62}$ ]]; then
  echo "application database role must be a simple PostgreSQL identifier" >&2
  exit 2
fi
if [[ "$SPREADFINDER_DB_APP_USER" == "$PGUSER" ]]; then
  echo "application database role must differ from the bootstrap role" >&2
  exit 3
fi

# psql reads both values from the environment so neither secret appears in argv.
# Identifiers and literals are quoted by PostgreSQL's format() before execution.
psql --no-psqlrc --set=ON_ERROR_STOP=1 <<'SQL'
\getenv app_user SPREADFINDER_DB_APP_USER
\getenv app_password SPREADFINDER_DB_APP_PASSWORD

SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION', :'app_user')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user')
\gexec
SELECT format(
  'ALTER ROLE %I WITH LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION',
  :'app_user', :'app_password'
)
\gexec
SELECT format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), :'app_user')
\gexec
SELECT format('GRANT USAGE ON SCHEMA public TO %I', :'app_user')
\gexec
SELECT format('GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I', :'app_user')
\gexec
SELECT format('GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO %I', :'app_user')
\gexec
SELECT format(
  'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
  :'app_user'
)
\gexec
SELECT format(
  'ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO %I',
  :'app_user'
)
\gexec
SQL

echo "application database role privileges initialized"
