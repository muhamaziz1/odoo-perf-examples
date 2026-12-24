# odoo-perf-examples

Companion code for the article series "Odoo Performance Optimization: From PostgreSQL Index to CQRS".
Teaching examples, not production modules. Read the article first: the code shows the mechanics, the article explains the trade-offs.

| Folder | Article | What it is |
|---|---|---|
| `article-4-matview/perf_matview_report` | Part 4: SQL Views and Materialized Views | Odoo 18 module: monthly posted totals per company from a PostgreSQL materialized view, with unique index, refresh cron, record rule and pivot/list menu |
| `article-5-replica` | Part 5: Read replica | Configuration, a ten-step checklist and a two-container Docker lab (PostgreSQL 16 primary and standby) with the scripts used for the article's numbers, plus a log reader that estimates how much load a replica would take, before you have one. No module: see its README |
| `article-6-readmodel/perf_live_balance` | Part 6: CQRS read model | Odoo 18 module: posted totals per account and month that equal the journal at every moment, report bookmarks ("this is what I sent"), and a list of what changed since. With a concurrency test and a script to measure it on your own data. Replaces `perf_cqrs_readmodel`, which gave wrong totals when two people posted at the same time |

## Article 4 module

Requires Odoo 18 with the `account` module. No other dependency.

```bash
odoo-bin -d <db> --addons-path=<odoo addons>,<path to>/article-4-matview -i perf_matview_report
```

Then open Reporting > Monthly Balance (materialized) in the Invoicing or Accounting app. Access is granted to the Invoicing and Read-only accounting groups, the same two groups that see the standard Reporting menu.

What it demonstrates, and where:

- `models/monthly_balance.py`, `init()`: creates the view idempotently. A hash of the SELECT is stored as a comment on the view, so editing the SELECT really rebuilds it (a bare `IF NOT EXISTS` would silently keep the old definition).
- Unique index on `(company_id, month)`: required by `REFRESH MATERIALIZED VIEW CONCURRENTLY`.
- `_cron_refresh()`: refreshes without blocking readers. The interval in `data/ir_cron.xml` (15 minutes) is a placeholder: set it from your own measured refresh time and the staleness the owner of the number accepts.
- `security/security.xml`: the record rule. Rules on `account.move.line` do not apply inside the view, so the report model needs its own.

Tested on Odoo 18.0 (fresh database; also with 5,000,000 posted journal lines, see the article): install, two consecutive upgrades, rebuild after a SELECT change, refresh after new posted entries (value changes only after refresh), and a user restricted to one company seeing only that company's rows. It was not tested on PostgreSQL 16 or later.

License: LGPL-3.
