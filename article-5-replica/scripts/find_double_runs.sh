#!/usr/bin/env bash
# Find methods marked @api.readonly that write anyway. When such a request runs on the
# read-only cursor and tries to write, Odoo 18 rolls back, logs
# "..., retrying with a read/write cursor" and runs the whole request again on the primary
# (odoo/http.py, around line 1952-1966). Each hit = a handler that ran twice.
#
# Works only when the read-only pool is ON, i.e. db_replica_host is set. Without it this
# returns zero no matter how wrong the decorators are. On staging you can point
# db_replica_host at the staging database itself.
#
# usage: bash find_double_runs.sh /var/log/odoo/odoo-server.log
LOG=${1:?path to the Odoo log}
echo "hits: $(grep -c 'retrying with a read/write cursor' "$LOG")"
grep 'retrying with a read/write cursor' "$LOG" \
  | sed -E 's/^[0-9-]+ [0-9:,]+ [0-9]+ [A-Z]+ [^ ]+ //' | sort | uniq -c | sort -rn | head -50
