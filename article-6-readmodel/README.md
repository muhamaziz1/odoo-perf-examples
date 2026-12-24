# Article 6: a CQRS read model for Odoo 18 that knows what changed

Companion code for Part 6 of the series *Odoo Performance Optimization: From PostgreSQL Index
to CQRS*. A teaching example, not a production module: read the article first.

`perf_live_balance` keeps posted debit and credit per company, account and month next to the journal,
and per customer or supplier for receivable and payable accounts. Three things follow from how it does that:

- the report equals the journal **at every moment**, also while people are posting and also when no
  scheduled job has run;
- you can **bookmark** a report on the day you send it, and later open it again exactly as it was;
- for every bookmark you can ask **what changed since**: which entry, which amount, when, and who.

![Report bookmarks: October unchanged, November changed after it was sent](docs/bookmarks.png)

![What changed: every journal item that went in or out of the November report since](docs/what-changed.png)

Both screenshots come from the article's lab database: Odoo 18, 5,000,000 synthetic journal items.

## How it works, in four rules

1. **Posting only appends.** A statement-level trigger on `account_move_line` writes what went out
   (minus) and what came in (plus) to `perf_live_pending`, in the same transaction as the journal
   item. It never updates a total, so two people posting to the same account do not wait for each other.
2. **The database records, not Python.** Merge Contacts and data fixes change journal items with plain
   SQL. An ORM hook does not see them. The trigger does.
3. **A report is the total plus what is still pending**, read in one statement. A scheduled job folds
   the pending changes into the totals every five minutes, but the report does not depend on it.
4. **Only one process folds**, so the change log has a true order. A bookmark is a number in that
   order. The report "as sent" is today's total minus every change with a higher number.

| File | What it shows |
|---|---|
| `models/capture.py` | The trigger. Transition tables, one run per statement, and how it finds out who made the change without ever blaming the wrong person. |
| `models/live_balance.py` | The tables, `PROJECTIONS` (which totals exist), `_compact()` (fold), `_trim()` (forget old changes). |
| `models/live_report.py` | The reports: total plus pending, or total minus later changes. |
| `models/bookmark.py` | "This is the report I sent": changes since, effect on profit, report as sent. |
| `models/check.py` | The daily check against the journal. A difference is corrected by adding a change to the log, so the correction is visible too. |
| `tests/` | Eleven tests, each in one transaction: merge contacts, merge accounts, deleted entries, plain SQL, trimming, company access. |
| `scripts/concurrency_test.py` | What those tests cannot do: several people posting, editing and deleting at the same moment. |
| `scripts/measure.py` | Measure it on a copy of your own database. |

## Install

Requires Odoo 18 with `account`. No other dependency. **Try it on a copy, not on production.**

```bash
odoo-bin -d <db> --addons-path=<odoo addons>,<path to>/article-6-readmodel -i perf_live_balance
```

- Installing builds the totals once from everything already posted. **Nobody can post while that
  runs** (24 to 31 seconds for 5,000,000 journal items in the lab), because PostgreSQL locks the
  journal items while a trigger is created. Plan it for a quiet hour. An upgrade takes the same lock
  for a much shorter time.
- Entries that other people post while the install is starting can be missing from the first totals.
  In a test with someone posting all the time, 90 journal items were. The daily check runs for the
  first time right after the install and adds them: after it, the difference was zero.
- Uninstalling removes the trigger, the tables and the parameter.

Menu: Invoicing or Accounting > Reporting > Live Balance.

| Scheduled job | Every | What it does |
|---|---|---|
| fold pending changes | 5 minutes | Keeps the pending table short, so that reports stay fast. Not needed for correctness. |
| check against the journal | day | Compares every total with the journal and corrects what differs. |
| forget old changes | day | Removes changes older than `perf_live_balance.keep_days` (system parameter, 400 when not set), but never one that a bookmark still needs. Delete old bookmarks to let the log shrink. |

## Test it yourself

```bash
# eleven functional tests
odoo-bin -d <test db> --addons-path=... --test-enable --test-tags /perf_live_balance --stop-after-init

# several people at once, 50 seconds, on a test database (it writes test entries)
python scripts/concurrency_test.py -c odoo.conf -d <test db> --test-database

# reading, bookmarks, folding, checking, bulk insert: on a copy of your database, rolled back
python scripts/measure.py -c odoo.conf -d <copy> --part read
```

In Git Bash on Windows, put `MSYS_NO_PATHCONV=1` in front of the first command. Without it, the shell
turns the test tag into a folder name and Odoo runs zero tests.

## Use it for another report

1. Every column you group by must be on the table you watch. The trigger sees one journal item, not
   its invoice. A column of another table can only be joined when the report is read, as the account
   type is here.
2. Count before you add a total: rows in the journal divided by rows in the summary. The lab data gives
   880 per account and month, and 14 for receivable and payable per partner. With the partner on every
   account it was 2, and that is not a summary any more.
3. The measure must be a sum or a count. An average is a sum divided by a count. "Largest invoice" or
   "number of different customers" cannot be corrected with a plus and a minus.
4. Add the column to the trigger, the log and the tables, add one line to `PROJECTIONS`, and run the
   three commands above again.

## Limits you should know

- Totals are per month. A bookmark must end on the last day of a month.
- Amounts are in the currency of each company. Do not add up companies with different currencies.
- Changing the **type** of an account is not a change to a journal item. The log does not show it, and
  the report "as sent" uses the type of today. When an account becomes receivable or payable, or stops
  being so, the totals per partner follow at the next daily check. The totals per account stay right.
- The user is empty when the change was made with plain SQL, Merge Contacts included. The program name
  and the time are always there.
- The log is not tamper-proof: whoever can write to the database can change it.
- Record rules on journal items do not apply to a separate table. The module has its own rule per
  company. If you restrict journal items further, you have to repeat that here.

## What was tested

Odoo 18.0 and PostgreSQL 16.11, one laptop, synthetic data (5,000,000 posted journal items in two
companies). The numbers are in the article.

- The eleven tests in `tests/`.
- `concurrency_test.py` for 50 seconds: 617 comparisons with the journal while people were working,
  383 of them with changes still pending, no difference; no posting had to be retried; 36 bookmarks
  taken in between, all of them read back exactly as sent. (Taking a bookmark can be retried by Odoo
  when it meets a fold: 7 times in that run.)
- Install while entries were being posted, dump and restore, upgrade, uninstall (no table or trigger
  left, posting works).

Not tested: real data, a real company, a database with replication, more than one Odoo server.

## The version before this one

Until 24 December 2026 this folder held `perf_cqrs_readmodel`: a queue of totals to recompute, filled
by ORM hooks. It passed all its tests, and it was wrong as soon as two people worked at the same time:

- an entry that committed while the cron ran could be missed, and the total stayed wrong with an empty queue;
- two postings for the same partner and month blocked each other, and one of them failed and had to be retried;
- Merge Contacts and SQL updates were not seen, and after a partner was changed in SQL the reconciliation still said OK.

It is still in the git history (commit `834a291`). Do not use it. If you installed it, uninstall it
before you install this one.

License: LGPL-3.
