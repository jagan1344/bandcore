#!/bin/sh
# Runs once, when the PostgreSQL container initialises an empty data volume.
# POSTGRES_USER is the container's superuser; it is used here and by nobody else.
set -eu
BONDCORE_DB_NAME="${POSTGRES_DB}" psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -f /bondcore-db/roles.sql
