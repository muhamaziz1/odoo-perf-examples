from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class PerfLiveBookmark(models.Model):
    """"This is the report I sent." Everything folded later has a higher change number."""
    _name = 'perf.live.bookmark'
    _description = 'Live balance: report bookmark'
    _order = 'id desc'

    name = fields.Char(required=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    period_end = fields.Date(required=True, string='Reported up to',
                             default=lambda self: fields.Date.context_today(self).replace(day=1) - timedelta(days=1))
    change_number = fields.Integer(readonly=True, copy=False)
    late_count = fields.Integer(compute='_compute_late', string='Changes since')
    late_profit = fields.Float(compute='_compute_late', digits=(16, 2), string='Effect on profit')

    @api.constrains('period_end')
    def _check_period_end(self):
        if any((mark.period_end + timedelta(days=1)).day != 1 for mark in self):
            raise ValidationError(_("Totals are kept per month: choose the last day of a month."))

    @api.model_create_multi
    def create(self, vals_list):
        # Fold first, in this same transaction. Now the totals are exactly what this
        # transaction sees, and the last change number marks that point.
        self.env['perf.live.change']._compact(wait=True)
        self.env.cr.execute("SELECT COALESCE(MAX(id), 0) FROM perf_live_change")
        number = self.env.cr.fetchone()[0]
        for vals in vals_list:
            vals['change_number'] = number
        return super().create(vals_list)

    def _compute_late(self):
        """One query for the whole list, not one per bookmark."""
        self.env.cr.execute("""
            SELECT b.id, COUNT(*), COALESCE(SUM(c.credit - c.debit) FILTER (
                       WHERE c.account_type LIKE 'income%%' OR c.account_type LIKE 'expense%%'), 0)
              FROM perf_live_bookmark b
              JOIN (SELECT id, company_id, account_type, month, debit, credit
                      FROM perf_live_change WHERE id > %s
                    UNION ALL
                    SELECT NULL, company_id, account_type, month, debit, credit
                      FROM perf_live_pending) c
                ON c.company_id = b.company_id AND c.month <= b.period_end
               AND (c.id IS NULL OR c.id > b.change_number)
             WHERE b.id = ANY(%s)
             GROUP BY b.id
        """, [min(self.mapped('change_number'), default=0), self.ids])
        late = {mark: (count, profit) for mark, count, profit in self.env.cr.fetchall()}
        for mark in self:
            mark.late_count, mark.late_profit = late.get(mark._origin.id, (0, 0.0))

    def action_changes(self):
        self.ensure_one()
        self.env['perf.live.change']._compact(wait=True)
        return {
            'type': 'ir.actions.act_window', 'name': _('Changed since: %s', self.name),
            'res_model': 'perf.live.change', 'view_mode': 'list,pivot',
            'domain': [('id', '>', self.change_number), ('company_id', '=', self.company_id.id),
                       ('month', '<=', self.period_end)],
        }

    def action_report(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'name': _('As sent: %s', self.name),
            'res_model': 'perf.live.report', 'view_mode': 'pivot,list',
            'domain': [('company_id', '=', self.company_id.id), ('month', '<=', self.period_end)],
            # Opens on the reported month. Take that filter away to see every month as it was.
            'context': {'live_as_of': self.change_number, 'search_default_month': str(self.period_end.replace(day=1))},
        }
