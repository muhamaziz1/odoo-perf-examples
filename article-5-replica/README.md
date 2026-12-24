# Article 5: a PostgreSQL read replica for Odoo 18

Companion material for Part 5 of the series *Odoo Performance Optimization: From PostgreSQL
Index to CQRS*. No Odoo module here: a replica is configuration, not code.

| Path | What it is |
|---|---|
| `primary/postgresql.replica.conf` | settings for the primary |
| `standby/postgresql.standby.conf` | settings for the standby, with the two decisions that matter |
| `odoo/odoo-replica.conf` | the two Odoo options, with the traps noted |
| `scripts/check_replica.sql` | is it streaming, how far behind, are reports being cancelled |
| `scripts/find_double_runs.sh` | find methods wrongly marked read-only (they run twice) |
| `scripts/replica_share.py` | how much of your load would move to a replica, read from the Odoo log before you buy one |
| `lab/` | a two-container lab (Docker) and the scripts used for the article's numbers |

## Checklist: ten steps

1. **Make sure the problem is read volume.** One slow report is an index, code or
   materialized-view problem (Parts 2 to 4). A replica helps when many reads compete with
   writes on one server, for example month-end, dashboards and exports during working hours.
   Check with `pg_stat_statements` which statements take the time during the busy hours.
2. **Put the standby on a different machine.** In the lab below, a standby on the same
   laptop moved the report's CPU away from the primary, but writes were still 17 to 35%
   slower than with no report at all. The shared parts (RAM, memory bus, the Odoo process)
   do not split.
3. **Prepare the primary.** `wal_level = replica` (default since PostgreSQL 10),
   `max_wal_senders`, a replication slot, a `replicator` role with `REPLICATION LOGIN`, and a
   `replication` line in `pg_hba.conf`. See `primary/` and `lab/init-primary.sh`.
4. **Clone it.** `pg_basebackup -h PRIMARY -U replicator -D DATADIR -R -X stream -c fast -S SLOT`.
   `-R` writes `standby.signal` and `primary_conninfo`. Note how long it takes: in the lab a
   1.4 GB database took 51 seconds.
5. **Decide the two standby settings.** `hot_standby_feedback` and
   `max_standby_streaming_delay`. With feedback off, a long report can be cancelled
   ("conflict with recovery"); with it on, reports survive but the primary keeps dead rows
   longer. See `standby/`.
6. **Verify streaming.** On the primary, `pg_stat_replication` must show `state = streaming`.
   Check the lag in bytes and seconds (`scripts/check_replica.sql`).
7. **Point Odoo at it.** `db_replica_host` and `db_replica_port` (see `odoo/`). Same
   credentials as the primary. Set the port explicitly: it does not inherit `db_port`.
8. **Test on staging first, before you have a replica.** Point `db_replica_host` at the staging
   database itself, restart, use the system, then run `scripts/find_double_runs.sh` on the log.
   Every hit is a method marked `@api.readonly` that writes: Odoo retries it on the primary, so
   its code runs twice.
9. **Write down the staleness budget and watch it.** Reads on the replica can be behind the
   primary. Monitor lag and `pg_stat_database_conflicts`, with an alert.
10. **Measure again from the user's side.** Time the slow screens and the posting of a
    transaction while reports run, before and after. If nothing moved, the reads you care
    about may not go through a read-only method (custom controllers and buttons stay on the
    primary).

## How much would move? Count before you buy

As soon as `db_replica_host` is set, Odoo 18 ends every HTTP log line with the cursor the request used
(`odoo/netsvc.py:104-106`): `ro` would go to the replica, `rw` stays on the primary, `ro->rw` was tried
read-only and ran twice. The address may be the database server you already have, so you can measure this
with no replica at all. On staging, or on production once `find_double_runs.sh` is clean:

```bash
python scripts/replica_share.py /var/log/odoo/odoo.log
```

Output from a small scripted session in the lab (one server, no replica):

```
cursor    requests    SQL seconds   share
ro              48            1.8     22%
rw              26            6.2     78%

Stays on the primary, heaviest first:
     2.8 s  /web/dataset/call_kw/account.move/create
     2.1 s  /web/dataset/call_kw/account.move/action_post
     0.9 s  /odoo
     0.2 s  /websocket
     0.1 s  /web/export/csv
```

The percentages are only that session's. Run it on a log of your own busy hours. It counts HTTP requests:
scheduled actions always use the primary and are not in it.

## What it looks like

An ordinary Journal Items pivot in an Odoo configured with `db_replica_host`. The panel below the
screenshot summarizes `pg_stat_activity`, sampled every second on both servers while the pivot
loaded: every active query was on the standby (port 5443), none on the primary.

![Journal Items pivot in Odoo with the active queries sampled during loading: all on the standby](docs/odoo-pivot-on-replica.png)

The same from PostgreSQL during the article's measured runs:

![pg_stat_activity: the report query runs on the standby, the primary has no active query](docs/pg-stat-activity-replica.png)

Lab data: 5,000,000 synthetic journal lines, two PostgreSQL 16 containers on one laptop.

## The lab

Two PostgreSQL 16 containers on one machine, each with its own CPUs and memory cap.
It approximates two servers; it is not two servers.

```bash
cd lab
export ODOO_DB_PASSWORD=change-me
docker compose up -d primary
# load your database into the primary (pg_restore into port 5442), then:
docker compose up -d standby          # pg_basebackup from the primary, then streams
```

Run two Odoo 18 instances on the same database (port 5442): one without `db_replica_host`, one
with `db_replica_host = 127.0.0.1` and `db_replica_port = 5443`. Then:

```bash
bash run_matrix.sh ./results          # posting latency with no report / report on primary / on replica
```

`load_writes.py` posts journal entries (create + post) through Odoo and times each one.
`run_report.py` keeps running the same `web_read_group` a Journal Items pivot sends.
Both talk JSON-RPC and need only the Python standard library.

Use a copy of a database, never production. The scripts post real journal entries.
