import logging
import time

from odoo import api, fields, models

from .read_model import _account_types

_logger = logging.getLogger(__name__)

# Compare totals per (company, account type, month): read model against the source.
# Grain is deliberately coarser than the read model: it is cheap, and it catches every
# missing or extra amount. It does NOT catch an amount that moved between two partners
# inside the same month and account type; compare per partner if you need that.
COMPARE = """
    WITH src AS (
        SELECT l.company_id, a.account_type, date_trunc('month', l.date)::date AS month,
               SUM(l.debit) AS debit, SUM(l.credit) AS credit
          FROM account_move_line l
          JOIN account_account a ON a.id = l.account_id
         WHERE l.parent_state = 'posted'
         GROUP BY 1, 2, 3
    ), rm AS (
        SELECT company_id, account_type, month, SUM(debit) AS debit, SUM(credit) AS credit
          FROM perf_partner_month
         GROUP BY 1, 2, 3
    )
    SELECT COALESCE(src.company_id, rm.company_id), COALESCE(src.account_type, rm.account_type),
           COALESCE(src.month, rm.month),
           COALESCE(rm.debit, 0), COALESCE(src.debit, 0),
           COALESCE(rm.credit, 0), COALESCE(src.credit, 0),
           count(*) OVER ()
      FROM src
      FULL JOIN rm ON rm.company_id = src.company_id AND rm.account_type = src.account_type
                  AND rm.month = src.month
"""


class PerfReadmodelReconRun(models.Model):
    _name = 'perf.readmodel.recon.run'
    _description = 'Read model reconciliation run'
    _order = 'run_at desc'
    _rec_name = 'run_at'

    run_at = fields.Datetime(readonly=True)
    duration_ms = fields.Float(readonly=True, digits=(16, 0))
    groups_checked = fields.Integer(readonly=True)
    mismatch_count = fields.Integer(readonly=True)
    status = fields.Selection([('ok', 'OK'), ('mismatch', 'MISMATCH')], readonly=True)
    line_ids = fields.One2many('perf.readmodel.recon.line', 'run_id', readonly=True)

    @api.model
    def reconcile(self):
        """Sync first (so pending queue items are not reported), then compare."""
        self.env['perf.partner.month'].sync()
        cr = self.env.cr
        started = time.perf_counter()
        cr.execute(COMPARE)
        rows = cr.fetchall()
        ms = (time.perf_counter() - started) * 1000
        groups = rows[0][7] if rows else 0
        bad = [r for r in rows if round(r[3] - r[4], 2) or round(r[5] - r[6], 2)]
        run = self.create({
            'run_at': fields.Datetime.now(),
            'duration_ms': ms,
            'groups_checked': groups,
            'mismatch_count': len(bad),
            'status': 'mismatch' if bad else 'ok',
            'line_ids': [(0, 0, {
                'company_id': r[0], 'account_type': r[1], 'month': r[2],
                'model_debit': r[3], 'source_debit': r[4],
                'model_credit': r[5], 'source_credit': r[6],
            }) for r in bad[:1000]],
        })
        if bad:
            _logger.warning("read model reconciliation: %d of %d groups differ from the source "
                            "(run id %s). Rebuild the read model and find what changed the "
                            "source outside the ORM.", len(bad), groups, run.id)
        return run

    @api.model
    def _cron_reconcile(self):
        self.reconcile()

    @api.model
    def action_reconcile(self):
        run = self.reconcile()
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': run.id,
            'view_mode': 'form', 'target': 'current',
        }


class PerfReadmodelReconLine(models.Model):
    _name = 'perf.readmodel.recon.line'
    _description = 'Read model reconciliation difference'
    _order = 'month desc'

    run_id = fields.Many2one('perf.readmodel.recon.run', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one('res.company', readonly=True)
    account_type = fields.Selection(selection=_account_types, readonly=True)
    month = fields.Date(readonly=True)
    model_debit = fields.Float(readonly=True)
    source_debit = fields.Float(readonly=True)
    model_credit = fields.Float(readonly=True)
    source_credit = fields.Float(readonly=True)
    diff_debit = fields.Float(compute='_compute_diff', store=True)
    diff_credit = fields.Float(compute='_compute_diff', store=True)

    @api.depends('model_debit', 'source_debit', 'model_credit', 'source_credit')
    def _compute_diff(self):
        for line in self:
            line.diff_debit = line.model_debit - line.source_debit
            line.diff_credit = line.model_credit - line.source_credit
