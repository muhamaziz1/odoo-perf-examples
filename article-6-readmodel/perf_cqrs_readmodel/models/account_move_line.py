from odoo import api, models

# The buckets (company, partner, account type, month) that the given lines belong to,
# read from the DATABASE, queued once each. Called before an update (old buckets)
# and after it (new buckets), so a line that moves between buckets marks both.
MARK_BUCKETS = """
    INSERT INTO perf_readmodel_dirty (company_id, partner_key, account_type, month)
    SELECT DISTINCT l.company_id, COALESCE(l.partner_id, 0), a.account_type,
           date_trunc('month', l.date)::date
      FROM account_move_line l
      JOIN account_account a ON a.id = l.account_id
     WHERE l.id = ANY(%s) AND l.date IS NOT NULL
    ON CONFLICT DO NOTHING
"""

# Columns that decide which bucket a line is in, or what it adds to it.
# parent_state and date are stored related fields (they follow the journal entry),
# so they change through the low-level _write_multi below, not through write().
BUCKET_FIELDS = frozenset({
    'company_id', 'partner_id', 'account_id', 'date', 'parent_state',
    'debit', 'credit', 'balance',
})


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    def _perf_rm_queue_on(self):
        return self.env['perf.partner.month']._sync_mode() == 'queue'

    def _perf_rm_mark(self):
        if self.ids:
            self.env.cr.execute(MARK_BUCKETS, [list(self.ids)])

    @api.model
    def _create(self, data_list):
        records = super()._create(data_list)
        if self._perf_rm_queue_on():
            records._perf_rm_mark()
        return records

    def _write_multi(self, vals_list):
        # _write_multi is what the ORM calls when it flushes, including recomputed and
        # related stored fields. Hooking write() instead would miss posting, because
        # parent_state changes as a related field of account.move.state.
        touched = (self and self._perf_rm_queue_on()
                   and any(BUCKET_FIELDS.intersection(vals) for vals in vals_list))
        if touched:
            self._perf_rm_mark()           # buckets as they are in the database now
        res = super()._write_multi(vals_list)
        if touched:
            self._perf_rm_mark()           # buckets after the update
        return res

    def unlink(self):
        if self._perf_rm_queue_on():
            # unlink() is a hard DELETE: queue the buckets while the rows still exist.
            self.flush_recordset(list(BUCKET_FIELDS))
            self._perf_rm_mark()
        return super().unlink()
