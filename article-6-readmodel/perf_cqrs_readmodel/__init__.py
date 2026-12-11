from . import models


def post_init_hook(env):
    """Start consistent: build the read model from the journal items already posted.
    On a large ledger this takes as long as a rebuild (about 80-90 s on 5M lines in the lab)."""
    env['perf.partner.month'].rebuild()


def uninstall_hook(env):
    """Remove the parameters the module writes at run time (sync stamps, watermark).
    The sync_mode parameter comes from a data file and is removed by Odoo itself."""
    env['ir.config_parameter'].sudo().search([('key', '=like', 'perf_cqrs_readmodel.%')]).unlink()
