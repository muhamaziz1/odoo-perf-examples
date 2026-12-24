"""What does the live balance cost, and what does it save, on YOUR data?

    python measure.py -c odoo.conf -d copy_of_my_db --part read      reports, with more and more pending changes
    python measure.py -c odoo.conf -d copy_of_my_db --part asof      the report as it was sent, and the bookmark list
    python measure.py -c odoo.conf -d copy_of_my_db --part compact   folding pending changes
    python measure.py -c odoo.conf -d copy_of_my_db --part check     the daily check
    python measure.py -c odoo.conf -d copy_of_my_db --part bulk      50,000 journal items at once, with and without triggers

Run it with the Python environment of Odoo, on a COPY of your database. Every part works inside one
transaction that is rolled back at the end, but while it runs it holds locks, and `bulk` blocks all
posting. Times are in milliseconds, through the Odoo ORM unless the line says SQL.
"""
import argparse
import logging
import time

import odoo
from odoo import SUPERUSER_ID, api

parser = argparse.ArgumentParser()
parser.add_argument('-c', '--config', required=True)
parser.add_argument('-d', '--database', required=True)
parser.add_argument('--part', choices=['read', 'asof', 'compact', 'check', 'bulk'], required=True)
args = parser.parse_args()
odoo.tools.config.parse_config(['-c', args.config, '-d', args.database, '--log-level=critical'])
logging.getLogger('odoo').setLevel(logging.CRITICAL)
registry = odoo.modules.registry.Registry(args.database)
from odoo.addons.perf_live_balance.models.check import DIFFERENCE, INNER  # noqa: E402

cr = registry.cursor()
env = api.Environment(cr, SUPERUSER_ID, {})
env = env(context={'allowed_company_ids': env['res.company'].search([]).ids})
cr.execute("SELECT count(*) FROM account_move_line WHERE parent_state = 'posted'")
LINES = cr.fetchone()[0]

# The same question to both sides: debit and credit per account and month.
MEASURES = ['debit', 'credit']
PER_ACCOUNT = ['account_id', 'month:month']
JOURNAL = """SELECT account_id, date_trunc('month', date)::date, SUM(debit), SUM(credit)
               FROM account_move_line WHERE parent_state = 'posted' GROUP BY 1, 2"""
# Pretend changes: copies of real journal items, spread over the whole journal.
FILL = """INSERT INTO {table} (company_id, account_id, account_type, partner_id, month, debit, credit, line_count,
                               move_id, move_name, uid, origin, happened_at)
          SELECT l.company_id, l.account_id, a.account_type, l.partner_id, date_trunc('month', l.date)::date,
                 l.debit, l.credit, 1, l.move_id, l.move_name, 1, 'measure', now()
            FROM account_move_line l JOIN account_account a ON a.id = l.account_id
           WHERE l.parent_state = 'posted' AND l.id %% %s = 0 LIMIT %s"""


def out(*what):
    print(*what, flush=True)


def ms(run, times=1):
    """Run it `times` times; the list of milliseconds and the last result."""
    spent = []
    for _i in range(times):
        env.invalidate_all()
        start = time.perf_counter()
        result = run()
        spent.append(round((time.perf_counter() - start) * 1000, 1))
    return spent, result


def sql(query, params=None):
    cr.execute(query, params)
    return cr.fetchall() if cr.description else cr.rowcount


def report(model, groupby, domain=(), **context):
    return env[model].with_context(**context).read_group(list(domain), MEASURES, groupby, lazy=False)


def fill(table, wanted):
    return sql(FILL.format(table=table), [max(1, LINES // wanted), wanted])


out('PostgreSQL', cr.connection.server_version, '| posted journal items', LINES)
if args.part == 'read':
    for table in ('perf_live_account', 'perf_live_partner'):
        out(table, sql("SELECT count(*), pg_size_pretty(pg_total_relation_size('%s')) FROM %s" % (table, table))[0])
    spent, journal = ms(lambda: sql(JOURNAL), 3)
    spent_orm, _rows = ms(lambda: env['account.move.line'].read_group(
        [('parent_state', '=', 'posted')], MEASURES, ['account_id', 'date:month'], lazy=False), 2)
    out('journal: SQL', spent, '| through Odoo', spent_orm)
    live = report('perf.live.report', PER_ACCOUNT)
    ours = sorted((r['account_id'][0], r['__range']['month:month']['from'], round(r['debit'], 2), round(r['credit'], 2)) for r in live)
    out('cells', len(ours), '| every cell equals the journal:',
        ours == sorted((a, str(m), round(float(d), 2), round(float(c), 2)) for a, m, d, c in journal))
    for wanted in (0, 1000, 10000, 100000):
        got = fill('perf_live_pending', wanted) if wanted else 0
        out('pending %6d' % got,
            '| per account and month', ms(lambda: report('perf.live.report', PER_ACCOUNT), 6)[0],
            '| per type and month', ms(lambda: report('perf.live.report', ['account_type', 'month:month']), 4)[0],
            '| partner table, per type and month', ms(lambda: report('perf.live.partner.report', ['account_type', 'month:month']), 3)[0])
        cr.rollback()
elif args.part == 'asof':
    for wanted in (1000, 10000, 100000):
        for company in env['res.company'].search([]):
            env['perf.live.bookmark'].create([
                {'name': 'measure', 'company_id': company.id, 'period_end': '%d-12-31' % year} for year in range(2015, 2027)])
        marks = env['perf.live.bookmark'].search([('name', '=', 'measure')])
        got, number = fill('perf_live_change', wanted), marks[0].change_number
        out('changes since the bookmark %6d' % got,
            '| as sent, per account and month', ms(lambda: report('perf.live.report', PER_ACCOUNT, live_as_of=number), 6)[0],
            '| list of', len(marks), 'bookmarks', ms(lambda: marks.read(['late_count', 'late_profit']), 4)[0])
        cr.rollback()
elif args.part == 'compact':
    for wanted in (100, 1000, 1000, 10000, 10000, 50000):
        got = fill('perf_live_pending', wanted)
        changes, spent = env['perf.live.change']._compact()
        out('compaction of %6d changes: %.0f ms' % (changes, spent))
        cr.rollback()
elif args.part == 'check':
    spent, rows = ms(lambda: sql('SELECT count(*) FROM (%s) d' % DIFFERENCE, {'since': '1900-01-01'}), 2)
    out('check against the journal, SQL:', spent, '| differences', rows[0][0])
    spent, rows = ms(lambda: sql(INNER))
    out('the two projections against each other, SQL:', spent, '| differences', rows[0][0])
elif args.part == 'bulk':
    names = sql("""SELECT string_agg(quote_ident(column_name), ', ') FROM information_schema.columns
                    WHERE table_name = 'account_move_line' AND table_schema = current_schema() AND column_name <> 'id'""")[0][0]
    COPY = f"""INSERT INTO account_move_line ({names})
               SELECT {names} FROM account_move_line WHERE parent_state = 'posted' AND id %% %s = 0 LIMIT 50000"""
    # The usual alternative: a row trigger that keeps the total itself up to date (inserts only).
    ROW_TRIGGER = """
        CREATE TABLE measure_total (company_id int, account_id int, partner_id int, month date, debit numeric, credit numeric);
        INSERT INTO measure_total SELECT company_id, account_id, COALESCE(partner_id, 0), month, debit, credit FROM perf_live_partner;
        CREATE UNIQUE INDEX measure_total_key ON measure_total (company_id, account_id, partner_id, month);
        CREATE FUNCTION measure_row() RETURNS trigger LANGUAGE plpgsql AS $body$ BEGIN
            INSERT INTO measure_total VALUES (NEW.company_id, NEW.account_id, COALESCE(NEW.partner_id, 0),
                                              date_trunc('month', NEW.date), NEW.debit, NEW.credit)
            ON CONFLICT (company_id, account_id, partner_id, month) DO UPDATE
            SET debit = measure_total.debit + EXCLUDED.debit, credit = measure_total.credit + EXCLUDED.credit;
            RETURN NULL; END $body$;
        CREATE TRIGGER measure_row AFTER INSERT ON account_move_line FOR EACH ROW EXECUTE FUNCTION measure_row()"""
    for label, prepare in (
            ('warm-up, no trigger', 'ALTER TABLE account_move_line DISABLE TRIGGER USER'),
            ('no trigger', 'ALTER TABLE account_move_line DISABLE TRIGGER USER'),
            ('live balance', 'SELECT 1'),
            ('row trigger that updates the total', 'ALTER TABLE account_move_line DISABLE TRIGGER USER;' + ROW_TRIGGER)):
        cr.execute(prepare)
        # the slices never touch the same rows twice, and EXPLAIN reports the time inside each trigger
        plan = [row[0] for row in sql('EXPLAIN (ANALYZE, BUFFERS OFF) ' + COPY, [max(1, LINES // 50000)])]
        out('%-36s' % label, '|'.join(line.strip() for line in plan
                                      if line.startswith('Execution') or 'perf_live' in line or 'measure_row' in line))
        cr.rollback()
cr.rollback()
cr.close()
