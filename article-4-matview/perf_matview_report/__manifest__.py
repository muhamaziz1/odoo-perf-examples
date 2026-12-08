{
    'name': 'Performance Example: Materialized View Report',
    'version': '18.0.1.0.0',
    'category': 'Accounting',
    'summary': 'Monthly posted totals per company from a PostgreSQL materialized view',
    'description': 'Companion code for Part 4 of the series "Odoo Performance '
                   'Optimization". Teaching example, not a production module.',
    'author': 'Aziz',
    'license': 'LGPL-3',
    'depends': ['account'],
    'data': [
        'security/ir.model.access.csv',
        'security/security.xml',
        'data/ir_cron.xml',
        'views/report_views.xml',
    ],
    'installable': True,
    'application': False,
}
