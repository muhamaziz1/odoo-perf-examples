import logging
import time

from odoo import api, fields, models

from .capture import COLUMNS, CREATE_CAPTURE, PARTNER

_logger = logging.getLogger(__name__)

# One log of changes, as many read models as you need. Each is a table and the columns it is
# grouped by. A report should read the smallest one that can answer it. Before you add one, count:
# if it does not have far fewer rows than the journal, it is not a summary.
PROJECTIONS = {
    'perf_live_account': ['company_id', 'account_id', 'month'],
    'perf_live_partner': ['company_id', 'account_id', 'partner_id', 'month'],
}

# One compaction at a time. The log gets a true order only because it has one writer.
LOCK = "SELECT pg_advisory_xact_lock(hashtext('perf_live_balance.compact'))"
TRY_LOCK = "SELECT pg_try_advisory_xact_lock(hashtext('perf_live_balance.compact'))"

LOG_COLUMNS = """
        id bigserial PRIMARY KEY, company_id int NOT NULL, account_id int NOT NULL, account_type varchar,
        partner_id int, month date NOT NULL, debit numeric NOT NULL, credit numeric NOT NULL,
        line_count int NOT NULL, move_id int, move_name varchar, uid int, origin varchar, happened_at timestamp
"""
TABLES = f"""
    CREATE TABLE IF NOT EXISTS perf_live_account (
        id serial PRIMARY KEY, company_id int NOT NULL, account_id int NOT NULL,
        month date NOT NULL, debit numeric NOT NULL, credit numeric NOT NULL, line_count int NOT NULL);
    CREATE INDEX IF NOT EXISTS perf_live_account_key ON perf_live_account (account_id, month, company_id);
    CREATE TABLE IF NOT EXISTS perf_live_partner (
        id serial PRIMARY KEY, company_id int NOT NULL, account_id int NOT NULL, partner_id int,
        month date NOT NULL, debit numeric NOT NULL, credit numeric NOT NULL, line_count int NOT NULL);
    CREATE INDEX IF NOT EXISTS perf_live_partner_key
        ON perf_live_partner (account_id, month, (COALESCE(partner_id, 0)), company_id);
    CREATE TABLE IF NOT EXISTS perf_live_pending ({LOG_COLUMNS});
    CREATE TABLE IF NOT EXISTS perf_live_change ({LOG_COLUMNS});
"""


def fold_sql(table, keys):
    """Add the logged changes with id > %(after)s to one projection.

    Reads the log and the touched totals only, never the journal: the cost follows the number
    of changes. Take the old total out, add the net change, put the new total back.
    """
    cols = ', '.join(keys)
    match = ' AND '.join('COALESCE(t.%s, 0) = COALESCE(n.%s, 0)' % (k, k) if k == 'partner_id'
                         else 't.%s = n.%s' % (k, k) for k in keys)
    back = ', '.join('t.' + k for k in keys)
    return f"""
        WITH net AS (
            SELECT {cols}, SUM(debit) AS debit, SUM(credit) AS credit, SUM(line_count) AS line_count
              FROM perf_live_change WHERE id > %(after)s GROUP BY {cols}
        ), old AS (
            DELETE FROM {table} t USING net n WHERE {match}
            RETURNING {back}, t.debit, t.credit, t.line_count
        )
        INSERT INTO {table} ({cols}, debit, credit, line_count)
        SELECT {cols}, SUM(debit), SUM(credit), SUM(line_count)
          FROM (SELECT * FROM old UNION ALL SELECT * FROM net) u
         GROUP BY {cols}
        HAVING SUM(line_count) <> 0 OR SUM(debit) <> 0 OR SUM(credit) <> 0
    """


class PerfLiveChange(models.Model):
    """Every change to a posted total, in order. Append-only. The projections are built from it.

    The tables are created here, without foreign keys, on purpose: Merge Contacts rewrites every
    table that has a foreign key to res_partner, and the trigger already records that change.
    Two mechanisms moving the same amount would count it twice.
    """
    _name = 'perf.live.change'
    _description = 'Live balance: change log'
    _auto = False
    _log_access = False
    _order = 'id desc'
    _rec_name = 'move_name'

    company_id = fields.Many2one('res.company', readonly=True)
    account_id = fields.Many2one('account.account', readonly=True)
    account_type = fields.Selection(selection=lambda self: self.env['account.account']._fields['account_type'].selection, readonly=True)
    partner_id = fields.Many2one('res.partner', readonly=True)
    month = fields.Date(readonly=True)
    debit = fields.Float(digits=(16, 2), readonly=True)
    credit = fields.Float(digits=(16, 2), readonly=True)
    line_count = fields.Integer(string='In / out', readonly=True, help='+1: a journal item came in. -1: one went out.')
    move_id = fields.Many2one('account.move', readonly=True, string='Journal Entry')
    move_name = fields.Char(readonly=True, string='Entry Number', help='Kept as text: still there when the entry is deleted.')
    uid = fields.Many2one('res.users', readonly=True, string='User', help='Empty when the change was made outside the ORM, with plain SQL.')
    origin = fields.Char(readonly=True, help='Name of the program that made the change')
    happened_at = fields.Datetime(string='When', readonly=True)

    def init(self):
        self.env.cr.execute(TABLES)
        self.env.cr.execute(CREATE_CAPTURE)

    @property
    def _table_query(self):
        # The log outlives what it points to. An entry can be deleted, a contact or an account
        # merged away, and Odoo raises an error on a link to a record that is gone. So the link
        # turns empty here, and the text copies stay.
        return """
            SELECT c.id, c.company_id, a.id AS account_id, c.account_type, p.id AS partner_id, c.month,
                   c.debit, c.credit, c.line_count, m.id AS move_id, COALESCE(m.name, c.move_name) AS move_name,
                   u.id AS uid, c.origin, c.happened_at
              FROM perf_live_change c
              LEFT JOIN account_account a ON a.id = c.account_id
              LEFT JOIN res_partner p ON p.id = c.partner_id
              LEFT JOIN account_move m ON m.id = c.move_id
              LEFT JOIN res_users u ON u.id = c.uid
        """

    @api.model
    def _build(self):
        """First build, at install. Later corrections go through perf.live.check, never here."""
        self.env.flush_all()
        cr = self.env.cr
        started = time.perf_counter()
        cr.execute(LOCK)
        cr.execute("DELETE FROM perf_live_pending; DELETE FROM perf_live_partner; DELETE FROM perf_live_account")
        cr.execute(f"""
            INSERT INTO perf_live_partner (company_id, account_id, partner_id, month, debit, credit, line_count)
            SELECT l.company_id, l.account_id, {PARTNER.format(line='l', account='a')}, date_trunc('month', l.date)::date,
                   SUM(l.debit), SUM(l.credit), COUNT(*)
              FROM account_move_line l JOIN account_account a ON a.id = l.account_id
             WHERE l.parent_state = 'posted'
             GROUP BY 1, 2, 3, 4
        """)
        rows = cr.rowcount
        cr.execute("""
            INSERT INTO perf_live_account (company_id, account_id, month, debit, credit, line_count)
            SELECT company_id, account_id, month, SUM(debit), SUM(credit), SUM(line_count)
              FROM perf_live_partner GROUP BY 1, 2, 3
        """)
        cr.execute("ANALYZE perf_live_partner; ANALYZE perf_live_account")
        ms = (time.perf_counter() - started) * 1000
        _logger.info("live balance: built %d partner totals in %.0f ms", rows, ms)
        return rows, ms

    @api.model
    def _compact(self, wait=False):
        """Move pending changes into the log and fold them into every projection.

        Reports do not depend on this: they add the pending rows themselves. It only keeps
        the pending table short. Returns (changes, ms).
        """
        self.env.flush_all()
        cr = self.env.cr
        started = time.perf_counter()
        cr.execute(LOCK if wait else TRY_LOCK)
        if not wait and not cr.fetchone()[0]:
            return 0, 0.0                  # another run is busy with it
        cr.execute("SELECT COALESCE(MAX(id), 0) FROM perf_live_change")
        after = cr.fetchone()[0]
        # DELETE ... RETURNING takes exactly the changes this transaction can see: a posting
        # that commits a moment later keeps its own rows, and they wait for the next run.
        cr.execute(f"""
            WITH taken AS (DELETE FROM perf_live_pending RETURNING *)
            INSERT INTO perf_live_change ({COLUMNS}) SELECT {COLUMNS} FROM taken ORDER BY id
        """)
        changes = cr.rowcount
        if changes:
            for table, keys in PROJECTIONS.items():
                cr.execute(fold_sql(table, keys), {'after': after})
        self.env.invalidate_all()
        return changes, (time.perf_counter() - started) * 1000

    @api.model
    def _trim(self, keep_days):
        """Forget changes older than `keep_days`, but never one that a bookmark still needs.

        A bookmark at change N subtracts the changes after N, so N and everything before it may
        go. The newest change always stays: the numbering starts from it.
        """
        cr = self.env.cr
        cr.execute(LOCK)
        cr.execute("""
            DELETE FROM perf_live_change
             WHERE happened_at < now() AT TIME ZONE 'UTC' - %s * interval '1 day'
               AND id <= COALESCE((SELECT MIN(change_number) FROM perf_live_bookmark), 9223372036854775807)
               AND id < (SELECT MAX(id) FROM perf_live_change)
        """, [keep_days])
        return cr.rowcount

    @api.model
    def _cron_compact(self):
        self._compact()

    @api.model
    def _cron_trim(self):
        days = self.env['ir.config_parameter'].sudo().get_param('perf_live_balance.keep_days', 400)
        self._trim(int(days))
