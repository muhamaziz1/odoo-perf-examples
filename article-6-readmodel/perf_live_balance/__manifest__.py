{
    'name': 'Performance Example: Live Balance (CQRS read model)',
    'version': '18.0.1.0.0',
    'category': 'Accounting',
    'summary': 'Posted totals that are exact at every moment, and that can say what changed since a report was sent',
    'author': 'Aziz',
    'license': 'LGPL-3',
    'depends': ['account'],
    'data': [
        'security/ir.model.access.csv',
        'security/security.xml',
        'data/ir_cron.xml',
        'views/live_views.xml',
    ],
    'post_init_hook': 'post_init_hook',
    'uninstall_hook': 'uninstall_hook',
    'installable': True,
}
