# -*- coding: utf-8 -*-
"""Keep a heavy report running: the same web_read_group a pivot view sends, over every
posted journal item, grouped by account and month. Runs THREADS parallel loops until
SECONDS have passed, then prints how long each report took.

web_read_group is marked @api.readonly in Odoo 18 (addons/web/models/models.py), so with
db_replica_host set it runs on the replica; without it, on the primary.

usage: python run_report.py URL DB LOGIN PASSWORD THREADS SECONDS OUT.csv
"""
import csv
import sys
import threading
import time

from odoo_rpc import Odoo, pct


def main():
    url, db, login, password, threads, seconds, out = sys.argv[1:8]
    threads, seconds = int(threads), float(seconds)
    stop = time.time() + seconds
    rows, lock = [], threading.Lock()

    def loop(k):
        o = Odoo(url, db, login, password)
        while time.time() < stop:
            _, ms = o.call('account.move.line', 'web_read_group',
                           [('parent_state', '=', 'posted')],
                           ['debit:sum', 'credit:sum', 'balance:sum'],
                           ['account_id', 'date:month'], lazy=False)
            with lock:
                rows.append((k, time.time(), round(ms, 1)))

    ts = [threading.Thread(target=loop, args=(k,)) for k in range(threads)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    with open(out, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['thread', 'epoch', 'ms'])
        w.writerows(rows)
    ms = [r[2] for r in rows]
    print('reports n=%d p50=%.0f p95=%.0f ms' % (len(ms), pct(ms, 50), pct(ms, 95)))


if __name__ == '__main__':
    main()
