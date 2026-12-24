# Article 6: a CQRS read model for Odoo 18

> **Known defect (24 December 2026). Do not use this module.** It was never tested with two transactions
> running at the same time, and it fails that test:
>
> - an entry that commits while the sync cron runs can be missed: the total stays wrong and the queue is empty;
> - two postings for the same partner and month block each other, and one of them fails and has to be retried;
> - Merge Contacts and SQL updates change journal items without the queue seeing them, and after a partner is
>   changed in SQL the reconciliation still reports OK.
>
> A replacement with a different design is being written. This version stays only until then.

Companion code for Part 6 of the series *Odoo Performance Optimization: From PostgreSQL Index
to CQRS*. A teaching example, not a production module: read the article first.

`perf_cqrs_readmodel` keeps posted debit and credit per company, partner, account type and month
in its own table (`perf.partner.month`). Reports read that table instead of scanning
`account_move_line`. Two layers keep it honest:

1. **A dirty-bucket queue.** Every create, write or unlink of a journal item that touches company,
   partner, account, date, state or amounts records which buckets (company, partner, account type,
   month) changed, before and after the change. A cron recomputes only those buckets.
2. **A daily reconciliation.** It compares the read model with the journal per company, account
   type and month and stores every difference it finds. Anything the queue could not see (a SQL
   `DELETE`, a restored backup, a bug) shows up here.

A second sync mode, `watermark` (system parameter `perf_cqrs_readmodel.sync_mode`), follows only
`write_date`. It is there to reproduce the trap described in the article: a deleted line has no
`write_date`, so a bucket that disappears completely is never corrected, not even by a full
re-sync from 1970. Do not use it for anything else.

## What it looks like

The read model in Odoo (Invoicing or Accounting > Reporting > Read Model (CQRS) > Partner Month):

![Partner Month pivot: posted debit and credit per month and account type](docs/readmodel-pivot.png)

A reconciliation run that caught a journal entry of 555.55 deleted in SQL, which no ORM hook can see:

![Reconciliation run with status MISMATCH and the difference per month and account type](docs/reconciliation-mismatch.png)

Both screenshots come from the article's lab database: Odoo 18, 5,000,000 synthetic journal lines.

## Install

Requires Odoo 18 with `account`. No other dependency.

```bash
odoo-bin -d <db> --addons-path=<odoo addons>,<path to>/article-6-readmodel -i perf_cqrs_readmodel
```

Installing builds the read model once from the lines already posted (`post_init_hook`). On the
article's 5,000,000 lines that rebuild took 80 to 92 seconds; plan the install accordingly.
Uninstalling drops the tables and removes the module's system parameters (`uninstall_hook`).

Menu: Invoicing or Accounting > Reporting > Read Model (CQRS). Partner Month (pivot, graph, list)
and Reconciliation are visible to the Invoicing and Read-only accounting groups. Sync now,
Reconcile now and Rebuild are for accounting managers.

## Where to look

| File | What it shows |
|---|---|
| `models/account_move_line.py` | The hooks. `_write_multi` is overridden, not `write`, because the ORM flush calls `_write_multi` directly (`odoo/models.py:6801` in 18.0), so a hook on `write` misses changes made by computes and onchanges. `account_type` on a journal item is a related field that is not stored (`addons/account/models/account_move_line.py:286`), so the hook joins `account_account`. `unlink` marks the buckets before the rows disappear. |
| `models/read_model.py` | `sync()`: takes the queued buckets with `DELETE ... RETURNING` (two cron runs cannot take the same bucket), deletes and re-inserts only those buckets. `rebuild()`: `TRUNCATE` and one `INSERT ... SELECT`. |
| `models/reconciliation.py` | `reconcile()`: a `FULL JOIN` of the journal and the read model per company, account type and month; differences are stored as lines and logged as a warning. |
| `data/ir_cron.xml` | Sync every 5 minutes, reconcile daily. Both intervals are placeholders: set them from your own measured sync time and the staleness the owner of the report accepts in writing. |
| `security/` | Access rights and multi-company record rules. Rules on `account.move.line` do not protect a separate table, so the read model needs its own. |

## What was tested, and what was not

On Odoo 18.0 and PostgreSQL 12.4, one laptop, synthetic data (5,000,000 posted journal items,
50,000 partners). Raw numbers are in the article.

- New posting, change of partner and amount after reset to draft, ORM delete: the read model
  matches the journal after sync.
- Watermark mode: wrong after a delete; when the whole bucket disappears it stays wrong even after
  a re-sync from 1970. Queue mode: correct in both cases.
- A `DELETE` in SQL: the queue sees nothing, reconciliation reports the difference, a rebuild
  repairs it.
- Install on an empty database and on a database with posted entries, two upgrades in a row,
  uninstall (no table or parameter left, posting still works).
- Posting cost of the hook: about 1.5 ms per posted entry for the queue insert itself; the
  difference in total posting time (p50 312 ms with the hook, 301 ms without) is within the noise.
- Sync cost: a few hundred queued buckets take about a second; above roughly a thousand buckets
  spread over many partners PostgreSQL switches to one sequential scan of the journal (11 to 23 s
  in the lab), still well below a rebuild.

Not tested: PostgreSQL 16 or later, several companies with real data, concurrent cron runs on
several workers, or a real chart of accounts with many account types.

License: LGPL-3.
