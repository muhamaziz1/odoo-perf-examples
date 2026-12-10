#!/bin/bash
# Runs once, when the primary data directory is first created.
# Creates a dedicated replication role and allows it in pg_hba.conf.
set -e
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d postgres <<SQL
CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD '${POSTGRES_PASSWORD}';
SELECT pg_create_physical_replication_slot('standby1');
SQL
echo "include_if_exists '/etc/postgresql/replica.conf'" >> "$PGDATA/postgresql.conf"
echo "host replication replicator all scram-sha-256" >> "$PGDATA/pg_hba.conf"
