import hashlib

from odoo import api, fields, models, tools

VIEW_NAME = 'perf_monthly_balance'

# One aggregate per company and month over posted journal items.
# The id column is required by Odoo; it is derived from the unique key so it
# stays stable across refreshes.
VIEW_SELECT = """
    SELECT (company_id::bigint * 1000000
            + EXTRACT(YEAR FROM month)::int * 12
            + EXTRACT(MONTH FROM month)::int)::bigint AS id,
           company_id,
           month,
           debit,
           credit,
           balance
      FROM (
            SELECT company_id,
                   date_trunc('month', date)::date AS month,
                   SUM(debit) AS debit,
                   SUM(credit) AS credit,
                   SUM(balance) AS balance
              FROM account_move_line
             WHERE parent_state = 'posted'
             GROUP BY company_id, date_trunc('month', date)::date
           ) AS agg
"""


class PerfMonthlyBalance(models.Model):
    _name = 'perf.monthly.balance'
    _description = 'Monthly posted balance per company (materialized view)'
    _auto = False
    _order = 'month desc, company_id'

    company_id = fields.Many2one('res.company', readonly=True)
    month = fields.Date(readonly=True)
    debit = fields.Float(readonly=True)
    credit = fields.Float(readonly=True)
    balance = fields.Float(readonly=True)

    def init(self):
        """Create the materialized view; idempotent and safe on every upgrade.

        CREATE ... IF NOT EXISTS alone would silently keep an old definition
        after you edit VIEW_SELECT. So the definition's hash is stored as a
        comment on the view, and the view is rebuilt only when it changes.
        """
        cr = self.env.cr
        digest = hashlib.sha256(VIEW_SELECT.encode()).hexdigest()
        cr.execute(
            "SELECT obj_description(c.oid, 'pg_class') FROM pg_class c "
            "WHERE c.relname = %s AND c.relkind = 'm'", [VIEW_NAME])
        row = cr.fetchone()
        if row and row[0] == digest:
            return
        cr.execute(f"DROP MATERIALIZED VIEW IF EXISTS {VIEW_NAME}")
        cr.execute(f"CREATE MATERIALIZED VIEW {VIEW_NAME} AS ({VIEW_SELECT})")
        # REFRESH ... CONCURRENTLY needs a unique index with no WHERE clause.
        cr.execute(
            f"CREATE UNIQUE INDEX {VIEW_NAME}_uniq "
            f"ON {VIEW_NAME} (company_id, month)")
        cr.execute(f"COMMENT ON MATERIALIZED VIEW {VIEW_NAME} IS %s", [digest])

    @api.model
    def _cron_refresh(self):
        """Refresh without blocking readers (needs the unique index above)."""
        self.env.flush_all()  # raw SQL does not see pending ORM writes
        self.env.cr.execute(
            f"REFRESH MATERIALIZED VIEW CONCURRENTLY {VIEW_NAME}")
        # The ORM cache does not know the view changed underneath it.
        self.env.invalidate_all()
