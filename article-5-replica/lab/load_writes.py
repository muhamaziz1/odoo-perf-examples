# -*- coding: utf-8 -*-
"""Post N small journal entries through Odoo (create + action_post) and time each one.

These are writes, so Odoo always sends them to the PRIMARY, replica or not.
The question the lab asks: does a heavy report running at the same time slow them down,
and does it matter whether that report runs on the primary or on the replica?

usage: python load_writes.py URL DB LOGIN PASSWORD N OUT.csv
"""
import csv
import random
import sys
import time

from odoo_rpc import Odoo, pct


def main():
    url, db, login, password, n, out = sys.argv[1:7]
    n = int(n)
    o = Odoo(url, db, login, password)
    journal, _ = o.call('account.journal', 'search_read', [('type', '=', 'general')], ['id'], limit=1)
    accounts, _ = o.call('account.account', 'search_read',
                         [('account_type', 'in', ('expense', 'income_other'))], ['id'], limit=2)
    if not journal or len(accounts) < 2:
        raise SystemExit('need one general journal and two expense/income accounts')
    jid, a1, a2 = journal[0]['id'], accounts[0]['id'], accounts[1]['id']
    rows = []
    for i in range(n):
        amount = round(random.uniform(10, 5000), 2)
        t = time.perf_counter()
        move_id, _ = o.call('account.move', 'create', {
            'journal_id': jid, 'ref': 'lab write %d' % i,
            'line_ids': [(0, 0, {'account_id': a1, 'debit': amount, 'credit': 0}),
                         (0, 0, {'account_id': a2, 'debit': 0, 'credit': amount})]})
        o.call('account.move', 'action_post', [move_id])
        ms = (time.perf_counter() - t) * 1000
        rows.append((i, time.time(), round(ms, 1)))
    with open(out, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['i', 'epoch', 'ms'])
        w.writerows(rows)
    ms = [r[2] for r in rows]
    print('writes n=%d p50=%.0f p95=%.0f max=%.0f ms' % (len(ms), pct(ms, 50), pct(ms, 95), max(ms)))


if __name__ == '__main__':
    main()
