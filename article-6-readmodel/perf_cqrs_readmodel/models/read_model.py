import logging
import time

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

PARAM = 'perf_cqrs_readmodel.'
TABLE = 'perf_partner_month'
DIRTY = 'perf_readmodel_dirty'

# Full rebuild: one row per (company, partner, account type, month) of posted lines.
FULL_SELECT = """
    SELECT l.company_id, l.partner_id, a.account_type,
           date_trunc('month', l.date)::date AS month,
           SUM(l.debit), SUM(l.credit), SUM(l.balance), COUNT(*)
      FROM account_move_line l
      JOIN account_account a ON a.id = l.account_id
     WHERE l.parent_state = 'posted'
     GROUP BY l.company_id, l.partner_id, a.account_type, date_trunc('month', l.date)::date
"""

# Recompute only the buckets listed in the temp table perf_rm_buckets.
# Delete-then-insert also handles a bucket whose last line was deleted: it disappears.
# Partner 0 stands for "no partner"; the two halves keep an equality on partner_id
# so PostgreSQL can use its index instead of comparing COALESCE() on every row.
RECOMPUTE = """
    DELETE FROM perf_partner_month r
     USING perf_rm_buckets b
     WHERE r.company_id = b.company_id
       AND COALESCE(r.partner_id, 0) = b.partner_key
       AND r.account_type = b.account_type
       AND r.month = b.month;

    INSERT INTO perf_partner_month
           (company_id, partner_id, account_type, month, debit, credit, balance, line_count)
    SELECT l.company_id, l.partner_id, a.account_type, b.month,
           SUM(l.debit), SUM(l.credit), SUM(l.balance), COUNT(*)
      FROM perf_rm_buckets b
      JOIN account_move_line l
        ON l.company_id = b.company_id AND l.partner_id = b.partner_key
       AND l.date >= b.month AND l.date < (b.month + interval '1 month')
      JOIN account_account a ON a.id = l.account_id AND a.account_type = b.account_type
     WHERE b.partner_key <> 0 AND l.parent_state = 'posted'
     GROUP BY l.company_id, l.partner_id, a.account_type, b.month
    UNION ALL
    SELECT l.company_id, NULL, a.account_type, b.month,
           SUM(l.debit), SUM(l.credit), SUM(l.balance), COUNT(*)
      FROM perf_rm_buckets b
      JOIN account_move_line l
        ON l.company_id = b.company_id AND l.partner_id IS NULL
       AND l.date >= b.month AND l.date < (b.month + interval '1 month')
      JOIN account_account a ON a.id = l.account_id AND a.account_type = b.account_type
     WHERE b.partner_key = 0 AND l.parent_state = 'posted'
     GROUP BY l.company_id, a.account_type, b.month;
"""


def _account_types(self):
    return self.env['account.account']._fields['account_type'].selection


class PerfPartnerMonth(models.Model):
    """The read model: a plain table, denormalised for reporting.

    Nothing in Odoo keeps it true by itself. Two layers do:
    1. a dirty-bucket queue filled by hooks on account.move.line (create, write, unlink),
       consumed by a cron that recomputes only those buckets;
    2. a daily reconciliation against the source, for changes that never pass
       through the ORM (cr.execute in some module, a psql data fix, a migration).
    """
    _name = 'perf.partner.month'
    _description = 'Posted totals per partner, account type and month (read model)'
    _order = 'month desc, partner_id'
    _log_access = False

    company_id = fields.Many2one('res.company', readonly=True, index=True)
    partner_id = fields.Many2one('res.partner', readonly=True, ondelete='set null')
    account_type = fields.Selection(selection=_account_types, readonly=True)
    month = fields.Date(readonly=True)
    debit = fields.Float(readonly=True)
    credit = fields.Float(readonly=True)
    balance = fields.Float(readonly=True)
    line_count = fields.Integer(readonly=True)

    def init(self):
        self.env.cr.execute(f"""
            CREATE UNIQUE INDEX IF NOT EXISTS {TABLE}_bucket_uniq
                ON {TABLE} (company_id, COALESCE(partner_id, 0), account_type, month)
        """)

    # ------------------------------------------------------------------ settings
    @api.model
    def _param(self, key, default=None):
        return self.env['ir.config_parameter'].sudo().get_param(PARAM + key, default)

    @api.model
    def _set_param(self, key, value):
        self.env['ir.config_parameter'].sudo().set_param(PARAM + key, value)

    @api.model
    def _sync_mode(self):
        """'queue' (default): dirty-bucket queue. 'watermark': write_date only,
        kept so the article's delete trap can be reproduced inside Odoo."""
        return self._param('sync_mode', 'queue')

    # ------------------------------------------------------------------ sync
    @api.model
    def _load_buckets_from_queue(self):
        cr = self.env.cr
        cr.execute("DROP TABLE IF EXISTS perf_rm_buckets")
        # DELETE ... RETURNING takes exactly the rows this transaction can see;
        # buckets queued by transactions that commit later stay for the next run.
        cr.execute(f"""
            CREATE TEMP TABLE perf_rm_buckets ON COMMIT DROP AS
            WITH taken AS (DELETE FROM {DIRTY}
                           RETURNING company_id, partner_key, account_type, month)
            SELECT DISTINCT company_id, partner_key, account_type, month FROM taken
        """)

    @api.model
    def _load_buckets_from_watermark(self):
        cr = self.env.cr
        since = self._param('watermark', '1970-01-01 00:00:00')
        cr.execute("DROP TABLE IF EXISTS perf_rm_buckets")
        # Finds rows whose write_date moved. A DELETED row has no write_date left
        # to find: that is the trap Article 6 is about.
        cr.execute("""
            CREATE TEMP TABLE perf_rm_buckets ON COMMIT DROP AS
            SELECT DISTINCT l.company_id, COALESCE(l.partner_id, 0) AS partner_key,
                   a.account_type, date_trunc('month', l.date)::date AS month
              FROM account_move_line l
              JOIN account_account a ON a.id = l.account_id
             WHERE l.write_date > %s AND l.date IS NOT NULL
        """, [since])

    @api.model
    def sync(self):
        """Bring the read model up to date. Returns (buckets, milliseconds)."""
        self.env.flush_all()  # the hooks run on flush; raw SQL must see everything
        cr = self.env.cr
        started = time.perf_counter()
        mode = self._sync_mode()
        if mode == 'watermark':
            new_mark = fields.Datetime.to_string(cr.now())
            self._load_buckets_from_watermark()
        else:
            self._load_buckets_from_queue()
        cr.execute("ANALYZE perf_rm_buckets")
        cr.execute("SELECT count(*) FROM perf_rm_buckets")
        buckets = cr.fetchone()[0]
        if buckets:
            cr.execute(RECOMPUTE)
        if mode == 'watermark':
            self._set_param('watermark', new_mark)
        ms = (time.perf_counter() - started) * 1000
        self._set_param('last_sync', fields.Datetime.to_string(fields.Datetime.now()))
        self._set_param('last_sync_info', '%s mode, %d buckets, %.0f ms' % (mode, buckets, ms))
        self.env.invalidate_all()
        _logger.info("read model sync (%s): %d buckets in %.0f ms", mode, buckets, ms)
        return buckets, ms

    @api.model
    def rebuild(self):
        """Throw the read model away and rebuild it from the source."""
        self.env.flush_all()
        cr = self.env.cr
        started = time.perf_counter()
        cr.execute(f"TRUNCATE {TABLE}")
        cr.execute(f"""
            INSERT INTO {TABLE}
                   (company_id, partner_id, account_type, month, debit, credit, balance, line_count)
            {FULL_SELECT}
        """)
        rows = cr.rowcount
        cr.execute(f"DELETE FROM {DIRTY}")
        self._set_param('watermark', fields.Datetime.to_string(cr.now()))
        ms = (time.perf_counter() - started) * 1000
        self._set_param('last_sync_info', 'rebuild, %d rows, %.0f ms' % (rows, ms))
        self.env.invalidate_all()
        _logger.info("read model rebuild: %d rows in %.0f ms", rows, ms)
        return rows, ms

    @api.model
    def _cron_sync(self):
        self.sync()

    # ------------------------------------------------------------------ UI buttons
    @api.model
    def _notify(self, title, message, kind='info'):
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'title': title, 'message': message, 'type': kind, 'sticky': False},
        }

    @api.model
    def action_sync(self):
        buckets, ms = self.sync()
        return self._notify('Read model synced', '%s mode: %d buckets recomputed in %.0f ms'
                            % (self._sync_mode(), buckets, ms))

    @api.model
    def action_rebuild(self):
        rows, ms = self.rebuild()
        return self._notify('Read model rebuilt', '%d rows in %.0f ms' % (rows, ms))


class PerfReadmodelDirty(models.Model):
    """Queue of buckets that need recomputing. Written with plain SQL by the hooks."""
    _name = 'perf.readmodel.dirty'
    _description = 'Read model: bucket waiting for recompute'
    _log_access = False

    company_id = fields.Integer(required=True)
    partner_key = fields.Integer(required=True, help='partner id, 0 = no partner')
    account_type = fields.Char(required=True)
    month = fields.Date(required=True)

    def init(self):
        self.env.cr.execute(f"""
            CREATE UNIQUE INDEX IF NOT EXISTS {DIRTY}_bucket_uniq
                ON {DIRTY} (company_id, partner_key, account_type, month)
        """)
