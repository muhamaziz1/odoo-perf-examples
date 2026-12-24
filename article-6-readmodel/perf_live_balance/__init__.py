from . import models
from .models.capture import DROP_CAPTURE


def post_init_hook(env):
    """Build the totals once from the journal items already posted."""
    env['perf.live.change']._build()


def uninstall_hook(env):
    """Runs before Odoo drops the tables: the trigger must go first, or posting would break."""
    env.cr.execute(DROP_CAPTURE)
    # not models of their own, so Odoo would leave them behind
    env.cr.execute("DROP TABLE IF EXISTS perf_live_pending, perf_live_account, perf_live_partner")
    env['ir.config_parameter'].search([('key', '=', 'perf_live_balance.keep_days')]).unlink()
