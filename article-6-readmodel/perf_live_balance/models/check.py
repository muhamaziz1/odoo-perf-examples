import logging
import time

from odoo import api, fields, models

from .capture import PARTNER

KEYS = 'company_id, account_id, partner_id, month'

_logger = logging.getLogger(__name__)

# Journal minus live totals, at the finest grain, in one statement and one snapshot.
# Nobody has to stop posting for it: a posting in progress is missing from both sides.
DIFFERENCE = f"""
    SELECT {KEYS}, SUM(debit) AS debit, SUM(credit) AS credit, SUM(line_count)::int AS line_count
      FROM (
        SELECT l.company_id, l.account_id, {PARTNER.format(line='l', account='a')} AS partner_id,
               date_trunc('month', l.date)::date AS month,
               SUM(l.debit) AS debit, SUM(l.credit) AS credit, COUNT(*) AS line_count
          FROM account_move_line l JOIN account_account a ON a.id = l.account_id
         WHERE l.parent_state = 'posted' AND l.date >= %(since)s
         GROUP BY 1, 2, 3, 4
        UNION ALL
        SELECT {KEYS}, -debit, -credit, -line_count FROM perf_live_partner WHERE month >= %(since)s
        UNION ALL
        SELECT {KEYS}, -debit, -credit, -line_count FROM perf_live_pending WHERE month >= %(since)s
      ) x
     GROUP BY {KEYS}
    HAVING SUM(debit) <> 0 OR SUM(credit) <> 0 OR SUM(line_count) <> 0
"""

# The other projections must add up to the finest one. Both sides are small: this is cheap.
INNER = """
    SELECT count(*) FROM (
        SELECT company_id, account_id, month FROM (
            SELECT company_id, account_id, month, debit, credit, line_count FROM perf_live_account
            UNION ALL
            SELECT company_id, account_id, month, -debit, -credit, -line_count FROM perf_live_partner) x
         GROUP BY 1, 2, 3 HAVING SUM(debit) <> 0 OR SUM(credit) <> 0 OR SUM(line_count) <> 0) y
"""


class PerfLiveCheck(models.Model):
    _name = 'perf.live.check'
    _description = 'Live balance: check against the journal'
    _order = 'id desc'
    _rec_name = 'create_date'

    since = fields.Date(readonly=True)
    duration_ms = fields.Float(readonly=True, digits=(16, 0))
    difference_count = fields.Integer(readonly=True, string='Differences')
    state = fields.Selection([('ok', 'Matches the journal'), ('repaired', 'Differences found and corrected')], readonly=True)

    @api.model
    def _run(self, since='1900-01-01'):
        """Compare, and append every difference as a correction. The correction is an ordinary
        change: it shows up in the log, with 'check' as its origin."""
        self.env.flush_all()
        cr = self.env.cr
        started = time.perf_counter()
        cr.execute(f"""
            INSERT INTO perf_live_pending ({KEYS}, debit, credit, line_count, account_type, uid, origin, happened_at)
            SELECT d.*, a.account_type, %(uid)s, 'check', now() AT TIME ZONE 'UTC'
              FROM ({DIFFERENCE}) d LEFT JOIN account_account a ON a.id = d.account_id
        """, {'since': since, 'uid': self.env.uid})
        found = cr.rowcount
        cr.execute(INNER)
        found += cr.fetchone()[0]          # reported, not repaired: it would be a bug in this module
        ms = (time.perf_counter() - started) * 1000
        if found:
            _logger.warning("live balance: %d totals differed from the journal and were corrected", found)
        return self.create({'since': since, 'duration_ms': ms, 'difference_count': found,
                            'state': 'repaired' if found else 'ok'})

    @api.model
    def _cron_check(self):
        self._run()
