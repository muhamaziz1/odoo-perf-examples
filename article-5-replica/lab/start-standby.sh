#!/bin/bash
# Standby entrypoint: clone the primary once with pg_basebackup, then run as a hot standby.
set -e
PGDATA=/var/lib/postgresql/data
if [ ! -s "$PGDATA/PG_VERSION" ]; then
  until pg_isready -h primary -p 5432 -q; do sleep 1; done
  echo "basebackup start: $(date -u +%FT%T.%3NZ)"
  # -R writes standby.signal + primary_conninfo; -S uses the slot made on the primary
  pg_basebackup -h primary -p 5432 -U replicator -D "$PGDATA" -R -X stream -c fast -S standby1 -P
  echo "basebackup end: $(date -u +%FT%T.%3NZ)"
  chmod 700 "$PGDATA"
  echo "include '/etc/postgresql/standby.conf'" >> "$PGDATA/postgresql.conf"
fi
exec postgres -D "$PGDATA"
