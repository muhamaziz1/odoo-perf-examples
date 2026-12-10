-- Run on the PRIMARY: is the standby connected, and how far behind is it?
SELECT application_name, client_addr, state, sync_state,
       pg_size_pretty(pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)) AS replay_lag_bytes,
       replay_lag                                                          AS replay_lag_time
FROM pg_stat_replication;

-- Run on the STANDBY: am I a standby, and how old is the last change I replayed?
SELECT pg_is_in_recovery()                                   AS is_standby,
       now() - pg_last_xact_replay_timestamp()               AS replay_age;
-- replay_age grows while the primary is idle (nothing new to replay): read it together
-- with replay_lag_bytes above, not on its own.

-- Run on the STANDBY: reports cancelled by "conflict with recovery", per database.
SELECT datname, confl_snapshot, confl_lock, confl_bufferpin, confl_deadlock
FROM pg_stat_database_conflicts
WHERE datname NOT IN ('template0', 'template1');

-- Run on EITHER: what is running right now (the screenshot in Article 5).
SELECT pid, usename, state, now() - query_start AS running_for, left(query, 80) AS query
FROM pg_stat_activity
WHERE datname = current_database() AND pid <> pg_backend_pid() AND state <> 'idle'
ORDER BY query_start;
