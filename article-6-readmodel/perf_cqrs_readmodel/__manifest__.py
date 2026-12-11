{
    'name': 'Performance Example: CQRS Read Model',
    'version': '18.0.1.0.0',
    'post_init_hook': 'post_init_hook',
    'uninstall_hook': 'uninstall_hook',
    'category': 'Accounting',
    'summary': 'Posted totals per partner, account type and month in a separate read model, '
               'kept in sync by a dirty-bucket queue and checked by a daily reconciliation',
    'description': 'Companion code for Part 6 of the series "Odoo Performance '
                   'Optimization". Teaching example, not a production module.',
    'author': 'Aziz',
    'license': 'LGPL-3',
    'depends': ['account'],
    'data': [
        'security/ir.model.access.csv',
        'security/security.xml',
        'data/ir_config_parameter.xml',
        'data/ir_cron.xml',
        'views/readmodel_views.xml',
    ],
    'installable': True,
    'application': False,
}
