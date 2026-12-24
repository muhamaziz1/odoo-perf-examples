from odoo import fields, models

DEPENDS = {'account.move.line': ['company_id', 'account_id', 'partner_id', 'date', 'debit', 'credit', 'parent_state']}


# The account type is read from the account, not stored: it can be edited on the account form.
# When the account itself was merged away, the log remembers the type it had. This is a join and not
# a subquery per row: after a large batch PostgreSQL priced that subquery so high that it spent more
# than a second compiling (JIT) a query that runs in twenty milliseconds.
ACCOUNT_TYPE = "COALESCE(a.account_type, x.old_type, merged.account_type)"
JOIN_ACCOUNT = """
              LEFT JOIN account_account a ON a.id = x.account_id
              LEFT JOIN (SELECT DISTINCT ON (account_id) account_id, account_type FROM perf_live_pending c
                          WHERE NOT EXISTS (SELECT 1 FROM account_account e WHERE e.id = c.account_id)
                          ORDER BY account_id
                        ) merged ON merged.account_id = x.account_id"""


class PerfLiveReport(models.Model):
    """The read side: a projection plus whatever has not been folded into it yet.

    One statement, one snapshot: the sum equals the journal at the moment the query runs,
    whether the compaction ran a minute ago or last week. With `live_as_of` in the context
    (a change number, see perf.live.bookmark) it takes the later changes back out.
    """
    _name = 'perf.live.report'
    _description = 'Live balance by account'
    _auto = False
    _order = 'month desc, account_id'
    _depends = DEPENDS
    _projection = 'perf_live_account'

    company_id = fields.Many2one('res.company', readonly=True)
    account_id = fields.Many2one('account.account', readonly=True)
    account_type = fields.Selection(selection=lambda self: self.env['account.account']._fields['account_type'].selection, readonly=True)
    month = fields.Date(readonly=True)
    debit = fields.Float(digits=(16, 2), readonly=True)
    credit = fields.Float(digits=(16, 2), readonly=True)
    balance = fields.Float(digits=(16, 2), readonly=True)
    line_count = fields.Integer(string='Journal Items', readonly=True)

    def _later(self):
        """The rows that complete the projection: (sign, FROM clause)."""
        as_of = self.env.context.get('live_as_of')
        if as_of is None:
            return '', 'perf_live_pending'                                   # now: add what is pending
        return '-', f'(SELECT * FROM perf_live_change WHERE id > {int(as_of)})'   # then: take the rest back out

    def _rows(self, extra=''):
        sign, later = self._later()
        cols = f'company_id, account_id, {extra} month'
        return f"""(SELECT id::bigint * 2 AS id, {cols}, NULL AS old_type, debit, credit, line_count FROM {self._projection}
                    UNION ALL
                    SELECT id * 2 + 1, {cols}, account_type, {sign}debit, {sign}credit, {sign}line_count FROM {later} c)"""

    @property
    def _table_query(self):
        return f"""
            SELECT x.id, x.company_id, a.id AS account_id, {ACCOUNT_TYPE} AS account_type, x.month,
                   x.debit, x.credit, x.debit - x.credit AS balance, x.line_count
              FROM {self._rows()} x{JOIN_ACCOUNT}
        """


class PerfLivePartnerReport(models.Model):
    _name = 'perf.live.partner.report'
    _inherit = 'perf.live.report'
    _description = 'Live balance by partner (receivable and payable)'
    _auto = False
    _projection = 'perf_live_partner'

    partner_id = fields.Many2one('res.partner', readonly=True, help='Kept for receivable and payable accounts only.')

    @property
    def _table_query(self):
        # `gone`: partners that no longer exist (Merge Contacts deletes them). Only the later rows
        # can still mention one, so the search for them stays small.
        return f"""
            SELECT x.id, x.company_id, a.id AS account_id, {ACCOUNT_TYPE} AS account_type,
                   CASE WHEN gone.partner_id IS NULL THEN x.partner_id END AS partner_id, x.month,
                   x.debit, x.credit, x.debit - x.credit AS balance, x.line_count
              FROM {self._rows('partner_id,')} x{JOIN_ACCOUNT}
              LEFT JOIN (SELECT DISTINCT partner_id FROM {self._later()[1]} c
                          WHERE partner_id IS NOT NULL
                            AND NOT EXISTS (SELECT 1 FROM res_partner p WHERE p.id = c.partner_id)
                        ) gone ON gone.partner_id = x.partner_id
        """
