"""Does the live balance stay exact while several people post at the same moment?

    python concurrency_test.py -c odoo.conf -d my_test_db --test-database [--seconds 50]

Run it with the Python environment of Odoo, and only on a TEST database: it creates contacts,
journals and journal entries, edits them, deletes them, and changes some with plain SQL.
Needs perf_live_balance installed and an account of type Receivable and one of type Income.
(If `import odoo` fails, add the folder of your Odoo source to PYTHONPATH.)

What runs at the same time, each in its own transactions:
  4 writers     post, edit, delete, change with SQL; one in ten rolls back at the end
  1 compactor   folds pending changes, as the cron does, but without a pause to speak of
  1 bookmarker  takes a bookmark every second, and copies the journal totals of that moment
  1 checker     compares the live totals with the journal, all the time, in one snapshot
At the end every bookmark is read back and compared with the copy.
"""
import argparse
import collections
import logging
import random
import sys
import threading
import time

import psycopg2

import odoo
from odoo import SUPERUSER_ID, api

parser = argparse.ArgumentParser()
parser.add_argument('-c', '--config', required=True)
parser.add_argument('-d', '--database', required=True)
parser.add_argument('--seconds', type=float, default=50)
parser.add_argument('--writers', type=int, default=4)
parser.add_argument('--pause', type=float, default=0.3, help='seconds between two compactions')
parser.add_argument('--test-database', action='store_true', help='yes, this database may be filled with test entries')
args = parser.parse_args()
if not args.test_database:
    sys.exit("This writes test entries into %s. Add --test-database if that is what you want." % args.database)

odoo.tools.config.parse_config(['-c', args.config, '-d', args.database, '--log-level=critical'])
logging.getLogger('odoo').setLevel(logging.CRITICAL)
registry = odoo.modules.registry.Registry(args.database)
from odoo.addons.perf_live_balance.models.check import DIFFERENCE, INNER  # noqa: E402

MONTHS = ['2026-09-10', '2026-10-10', '2026-11-10']
JOURNAL_NOW = """
    SELECT a.account_type, date_trunc('month', l.date)::date, SUM(l.debit), SUM(l.credit)
      FROM account_move_line l JOIN account_account a ON a.id = l.account_id
     WHERE l.parent_state = 'posted' GROUP BY 1, 2 HAVING SUM(l.debit) <> 0 OR SUM(l.credit) <> 0 ORDER BY 1, 2
"""
AS_SENT = """
    SELECT a.account_type, x.month, SUM(d), SUM(c)
      FROM (SELECT account_id, month, debit AS d, credit AS c FROM perf_live_account
            UNION ALL
            SELECT account_id, month, -debit, -credit FROM perf_live_change WHERE id > %s) x
      JOIN account_account a ON a.id = x.account_id
     GROUP BY 1, 2 HAVING SUM(d) <> 0 OR SUM(c) <> 0 ORDER BY 1, 2
"""

stop = threading.Event()
lock = threading.Lock()
count = collections.Counter()
errors, bookmarks = [], []


def add(key, n=1):
    with lock:
        count[key] += n


class transaction:
    """A new cursor and environment; commits at the end unless `keep` is turned off."""
    def __enter__(self):
        self.env = api.Environment(registry.cursor(), SUPERUSER_ID, {})
        self.keep = True
        return self

    def __exit__(self, kind, error, trace):
        cr = self.env.cr
        try:
            if kind is None and self.keep:
                self.env.flush_all()
                cr.commit()
            else:
                cr.rollback()
        finally:
            cr.close()


with transaction() as t:
    env = t.env
    in_company = [('company_ids', 'in', env.company.ids)]
    RECEIVABLE = env['account.account'].search([('account_type', '=', 'asset_receivable')] + in_company, limit=1).id
    INCOME = env['account.account'].search([('account_type', '=', 'income')] + in_company, limit=1).id
    if not (RECEIVABLE and INCOME):
        sys.exit("No Receivable or Income account in company %s" % env.company.name)
    stamp = int(time.time()) % 1000
    JOURNALS = [env['account.journal'].create(
        {'name': 'Concurrency %d' % i, 'code': 'C%d%03d' % (i, stamp), 'type': 'general'}).id for i in range(args.writers)]
    PARTNERS = env['res.partner'].create([{'name': 'Concurrency %d' % i} for i in range(5)]).ids


def post(env, journal, partner, amount, date):
    move = env['account.move'].create({'journal_id': journal, 'date': date, 'line_ids': [
        (0, 0, {'account_id': RECEIVABLE, 'partner_id': partner, 'debit': amount, 'credit': 0}),
        (0, 0, {'account_id': INCOME, 'partner_id': partner, 'debit': 0, 'credit': amount})]})
    move.action_post()
    return move.id


def writer(number):
    rnd, mine = random.Random(100 + number), []
    while not stop.is_set():
        what, new, gone = 'posted', None, None
        try:
            with transaction() as t:
                cr = t.env.cr
                cr.execute('SELECT 1')     # the snapshot starts here, as it does in a real request
                dice, amount, partner = rnd.random(), rnd.randint(1, 9999) / 100, rnd.choice(PARTNERS)
                if dice < .55 or len(mine) < 3:
                    new = post(t.env, JOURNALS[number], partner, amount, rnd.choice(MONTHS))
                else:
                    old = rnd.choice(mine)
                    move = t.env['account.move'].browse(old)
                    if dice < .75:
                        what = 'edited'
                        move.button_draft()
                        debit, credit = move.line_ids.sorted('debit', reverse=True)
                        move.write({'line_ids': [
                            (1, debit.id, {'debit': amount, 'credit': 0, 'partner_id': partner}),
                            (1, credit.id, {'debit': 0, 'credit': amount, 'partner_id': partner})]})
                        move.action_post()
                    elif dice < .85:
                        what, gone = 'deleted', old
                        move.button_draft()
                        move.with_context(force_delete=True).unlink()
                    elif dice < .95:
                        what = 'partner changed with SQL'
                        cr.execute('UPDATE account_move_line SET partner_id = %s WHERE move_id = %s', [partner, old])
                    else:
                        what, gone = 'deleted with SQL', old
                        cr.execute('DELETE FROM account_move_line WHERE move_id = %s', [old])
                t.env.flush_all()
                time.sleep(rnd.random() * .15)       # stay open for a moment, so that others overlap
                if rnd.random() < .1:
                    t.keep, new, gone, what = False, None, None, 'rolled back'
            add(what)
            if new:
                mine.append(new)
            if gone:
                mine.remove(gone)
        except psycopg2.errors.OperationalError as error:
            add('POSTING HAD TO BE RETRIED: ' + type(error).__name__)
        except Exception as error:  # noqa: BLE001
            add('error')
            errors.append(repr(error)[:200])


def compactor():
    while not stop.is_set():
        try:
            with transaction() as t:
                changes, _ms = t.env['perf.live.change']._compact()
            add('compactions')
            add('changes folded', changes)
        except psycopg2.errors.OperationalError as error:
            add('compaction retried: ' + type(error).__name__)
        time.sleep(args.pause)


def bookmarker():
    while not stop.is_set():
        try:
            with transaction() as t:
                mark = t.env['perf.live.bookmark'].create({'name': 'Concurrency test', 'period_end': '2026-12-31'})
                t.env.cr.execute(JOURNAL_NOW)
                copy = (mark.id, mark.change_number, t.env.cr.fetchall())
            bookmarks.append(copy)
        except psycopg2.errors.OperationalError as error:
            add('bookmark retried: ' + type(error).__name__)
        time.sleep(1)


def checker():
    while not stop.is_set():
        with transaction() as t:
            cr = t.env.cr
            cr.execute('SELECT count(*) FROM (%s) d' % DIFFERENCE, {'since': '1900-01-01'})
            wrong = cr.fetchone()[0]
            cr.execute(INNER)
            wrong += cr.fetchone()[0]
            cr.execute('SELECT count(*) FROM perf_live_pending')
            pending = cr.fetchone()[0]
        add('checks')
        add('checks while changes were pending', int(pending > 0))
        add('CHECKS THAT DIFFERED', int(wrong > 0))
        time.sleep(.02)


threads = [threading.Thread(target=writer, args=(i,)) for i in range(args.writers)]
threads += [threading.Thread(target=run) for run in (compactor, bookmarker, checker)]
for thread in threads:
    thread.start()
time.sleep(args.seconds)
stop.set()
for thread in threads:
    thread.join(60)

with transaction() as t:
    cr, wrong = t.env.cr, 0
    for _id, number, copy in bookmarks:
        cr.execute(AS_SENT, [number])
        wrong += cr.fetchall() != copy
    cr.execute('SELECT count(*) FROM (%s) d' % DIFFERENCE, {'since': '1900-01-01'})
    left = cr.fetchone()[0]
    t.env['perf.live.bookmark'].browse([mark[0] for mark in bookmarks]).unlink()

for key in sorted(count):
    print('%-45s %d' % (key, count[key]))
print('%-45s %d' % ('bookmarks taken under load', len(bookmarks)))
print('%-45s %d' % ('BOOKMARKS THAT READ BACK WRONG', wrong))
print('%-45s %d' % ('DIFFERENCES AT THE END', left))
for error in errors[:3]:
    print('error:', error)
bad = wrong or left or errors or count['CHECKS THAT DIFFERED'] or not count['checks while changes were pending']
print('RESULT:', 'FAILED' if bad else 'passed')
sys.exit(1 if bad else 0)
