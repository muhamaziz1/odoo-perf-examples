from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged

from ..models.check import DIFFERENCE, INNER

AS_SENT = """
    SELECT a.account_type, SUM(l.debit), SUM(l.credit)
      FROM account_move_line l JOIN account_account a ON a.id = l.account_id
     WHERE l.parent_state = 'posted' AND l.company_id = %s AND l.date <= %s
     GROUP BY 1 HAVING SUM(l.debit) <> 0 OR SUM(l.credit) <> 0 ORDER BY 1
"""


@tagged('post_install', '-at_install')
class TestLiveBalance(TransactionCase):
    """One transaction only. What happens when several people post at once is tested by
    scripts/concurrency_test.py: a TransactionCase cannot do that."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.journal = cls.env['account.journal'].create({'name': 'Live', 'code': 'LIVE', 'type': 'general'})
        cls.receivable = cls._account('LIVE1', 'asset_receivable')
        cls.income = cls._account('LIVE2', 'income')
        cls.partner, cls.other = cls.env['res.partner'].create([{'name': 'Live A'}, {'name': 'Live B'}])
        cls.change = cls.env['perf.live.change']
        cls.change._build()

    @classmethod
    def _account(cls, code, account_type, company=None):
        company = company or cls.company
        return cls.env['account.account'].with_company(company).create({
            'name': code, 'code': code, 'account_type': account_type,
            'company_ids': [Command.set(company.ids)], 'reconcile': account_type == 'asset_receivable',
        })

    def post(self, amount, date='2026-10-15', partner=None, income=None):
        partner = partner or self.partner
        move = self.env['account.move'].create({'journal_id': self.journal.id, 'date': date, 'line_ids': [
            Command.create({'account_id': self.receivable.id, 'partner_id': partner.id, 'debit': amount}),
            Command.create({'account_id': (income or self.income).id, 'partner_id': partner.id, 'credit': amount}),
        ]})
        move.action_post()
        self.env.flush_all()
        return move

    def assertExact(self):
        self.env.flush_all()
        self.env.cr.execute(DIFFERENCE, {'since': '1900-01-01'})
        self.assertEqual(self.env.cr.fetchall(), [], "live totals must equal the journal")

    def bookmark(self, period_end='2026-10-31'):
        """A bookmark, and the totals read from the journal at that same moment."""
        mark = self.env['perf.live.bookmark'].create({'name': 'Sent', 'period_end': period_end})
        self.env.cr.execute(AS_SENT, [mark.company_id.id, mark.period_end])
        return mark, [(kind, round(float(d), 2), round(float(c), 2)) for kind, d, c in self.env.cr.fetchall()]

    def read(self, action, model=None):
        rows = self.env[model or action['res_model']].with_context(**action.get('context', {})).read_group(
            action['domain'], ['debit', 'credit'], ['account_type'])
        rows = [(row['account_type'], round(row['debit'], 2), round(row['credit'], 2)) for row in rows]
        return sorted((row for row in rows if row[1] or row[2]), key=lambda row: str(row[0]))

    def assertAsSent(self, mark, frozen):
        for model in ('perf.live.report', 'perf.live.partner.report'):
            self.assertEqual(self.read(mark.action_report(), model), frozen, model)

    def open_changes(self, mark):
        """What the web client asks for when someone presses "What changed?"."""
        action = mark.action_changes()
        spec = {name: {'fields': {'display_name': {}}} for name in ('account_id', 'partner_id', 'move_id', 'uid')}
        spec.update({name: {} for name in ('move_name', 'account_type', 'debit', 'credit', 'line_count', 'origin')})
        return self.env[action['res_model']].web_search_read(action['domain'], spec)['records']

    def test_exact_with_and_without_compaction(self):
        move = self.post(100)
        self.assertExact()
        self.change._compact()
        self.assertExact()
        move.button_draft()
        self.assertExact()
        move.line_ids.filtered('debit').with_context(check_move_validity=False).write({'debit': 130})
        move.line_ids.filtered('credit').write({'credit': 130})
        move.write({'name': '/', 'date': '2026-11-20'})       # another month: Odoo gives a new number
        move.action_post()
        self.assertExact()
        self.change._compact()
        self.assertExact()
        self.env.cr.execute("SELECT count(*) FROM perf_live_change WHERE move_name IS NULL OR move_name = '/'")
        self.assertEqual(self.env.cr.fetchone()[0], 0, "every change must carry an entry number")
        self.env.cr.execute(INNER)
        self.assertEqual(self.env.cr.fetchone()[0], 0, "both projections must agree")

    def test_plain_sql_is_seen_and_not_blamed_on_anyone(self):
        move = self.post(100)
        self.change._compact()
        mark, frozen = self.bookmark()
        # an older write_date, as if the entry had been posted by an earlier transaction
        self.env.cr.execute("UPDATE account_move_line SET write_date = write_date - interval '1 hour' WHERE move_id = %s", [move.id])
        self.env.cr.execute("UPDATE account_move_line SET debit = debit * 2, credit = credit * 2 WHERE move_id = %s", [move.id])
        self.assertExact()
        records = self.open_changes(mark)
        self.assertEqual(len(records), 4)
        self.assertFalse(any(record['uid'] for record in records))
        self.assertAsSent(mark, frozen)

    def test_deleted_entry_stays_in_the_log(self):
        move = self.post(555.55)
        name = move.name
        mark, frozen = self.bookmark()
        move.button_draft()
        move.with_context(force_delete=True).unlink()
        self.assertExact()
        self.assertEqual((mark.late_count, mark.late_profit), (2, -555.55))
        records = self.open_changes(mark)
        self.assertEqual({record['move_name'] for record in records}, {name})
        self.assertFalse(any(record['move_id'] for record in records))
        self.assertAsSent(mark, frozen)

    def test_merge_contacts(self):
        for folded in (True, False):
            keep, gone = self.env['res.partner'].create([{'name': 'Keep'}, {'name': 'Gone'}])
            self.post(30, partner=keep)
            self.post(12, partner=gone)
            if folded:
                self.change._compact()
            mark, frozen = self.bookmark()
            self.env['base.partner.merge.automatic.wizard']._merge((keep | gone).ids, keep)
            self.assertExact()
            groups = self.env['perf.live.partner.report'].web_read_group(
                [('account_type', '=', 'asset_receivable'), ('partner_id', '=', keep.id)], ['debit'], ['partner_id'])
            self.assertEqual(groups['groups'][0]['debit'], 42)
            # nothing on the profit and loss moved, and the log can still be opened
            self.assertEqual(mark.late_profit, 0)
            self.assertEqual(len(self.open_changes(mark)), 2, "only the receivable lines carry a partner")
            self.assertAsSent(mark, frozen)
            self.env['perf.live.partner.report'].with_context(live_as_of=mark.change_number).web_read_group(
                [], ['debit'], ['partner_id'])

    def test_merge_accounts(self):
        branch = self.env['res.company'].create({'name': 'Live branch company'})
        self.env.user.company_ids |= branch
        env = self.env(context=dict(self.env.context, allowed_company_ids=(self.company | branch).ids))
        gone = self._account('LIVE3', 'income')
        keep = self._account('LIVE3', 'income', branch)
        self.post(70, income=gone)
        mark, frozen = self.bookmark()
        env['account.merge.wizard']._action_merge(env['account.account'].browse([keep.id, gone.id]))
        self.assertFalse(gone.exists())
        self.assertExact()
        now = {'res_model': 'perf.live.report', 'domain': mark.action_report()['domain']}
        for _step in ('still pending', 'folded'):
            self.assertEqual(self.read(now), frozen, "the type of the merged account must not get lost")
            self.assertEqual(self.read(now, 'perf.live.partner.report'), frozen)
            self.assertAsSent(mark, frozen)
            self.assertEqual(mark.late_profit, 0)
            self.assertEqual(len(self.open_changes(mark)), 2)      # this folds what was pending

    def test_trim_keeps_what_bookmarks_need(self):
        self.post(1)
        self.change._compact()
        self.post(2)
        mark, frozen = self.bookmark()
        self.post(4)
        self.change._compact()
        self.env.cr.execute("UPDATE perf_live_change SET happened_at = happened_at - interval '500 days'")
        self.assertGreater(self.change._trim(400), 0)
        self.assertEqual(mark.late_count, 2)
        self.assertAsSent(mark, frozen)
        mark.unlink()
        self.env.cr.execute("SELECT MAX(id) FROM perf_live_change")
        newest = self.env.cr.fetchone()[0]
        self.change._trim(400)
        self.env.cr.execute("SELECT array_agg(id) FROM perf_live_change")
        self.assertEqual(self.env.cr.fetchone()[0], [newest], "the numbering must never start over")
        mark, frozen = self.bookmark()
        self.post(8)
        self.assertExact()
        self.assertAsSent(mark, frozen)

    def test_check_repairs_what_the_trigger_missed(self):
        move = self.post(100)
        self.change._compact()
        self.env.cr.execute("ALTER TABLE account_move_line DISABLE TRIGGER perf_live_delete")
        self.env.cr.execute("DELETE FROM account_move_line WHERE move_id = %s AND debit > 0", [move.id])
        self.env.cr.execute("ALTER TABLE account_move_line ENABLE TRIGGER perf_live_delete")
        check = self.env['perf.live.check']._run()
        self.assertEqual((check.state, check.difference_count), ('repaired', 1))
        self.assertExact()
        self.assertEqual(self.env['perf.live.check']._run().state, 'ok')

    def test_reports_never_write(self):
        """So they can run on a read replica (Part 5 of the series)."""
        self.post(100)
        self.bookmark()
        self.post(5)
        cr = self.env.cr
        cr.execute("SAVEPOINT before_read_only; SET TRANSACTION READ ONLY")
        try:
            for model in ('perf.live.report', 'perf.live.partner.report'):
                self.assertTrue(self.env[model].read_group([], ['debit'], ['account_type']))
            self.assertTrue(self.env['perf.live.bookmark'].search_read([], ['name', 'late_count', 'late_profit']))
            self.env['perf.live.change'].search_read([], ['move_name'], limit=5)
        finally:
            cr.execute("ROLLBACK TO SAVEPOINT before_read_only")

    def test_other_company_is_not_visible(self):
        self.post(100)
        other = self.env['res.company'].create({'name': 'Live other company'})
        user = self.env['res.users'].create({
            'name': 'Live reader', 'login': 'live_reader', 'company_id': other.id, 'company_ids': [Command.set(other.ids)],
            'groups_id': [Command.set([self.env.ref('base.group_user').id, self.env.ref('account.group_account_readonly').id])],
        })
        for model in ('perf.live.report', 'perf.live.partner.report', 'perf.live.change', 'perf.live.bookmark'):
            self.bookmark()
            self.assertFalse(self.env[model].with_user(user).search_count([]), model)

    def test_partner_only_on_receivable_and_payable(self):
        self.post(100)
        self.change._compact()
        self.env.cr.execute("SELECT account_id, partner_id FROM perf_live_partner WHERE account_id IN %s ORDER BY account_id",
                            [(self.receivable.id, self.income.id)])
        self.assertEqual(self.env.cr.fetchall(), [(self.receivable.id, self.partner.id), (self.income.id, None)])

    def test_period_must_end_a_month(self):
        with self.assertRaises(ValidationError):
            self.bookmark('2026-10-15')
