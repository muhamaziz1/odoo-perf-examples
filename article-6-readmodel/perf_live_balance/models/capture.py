"""The write side: one statement-level trigger on account_move_line.

It never updates a total. It appends what a statement took away (-old) and what it added (+new),
in the same transaction as the journal item itself. So a total and its journal commit together or
not at all, and two people posting to the same account never wait for each other here.

Why a trigger and not an ORM hook: standard Odoo itself changes journal items with plain SQL.
Merge Contacts does it (odoo/addons/base/wizard/base_partner_merge.py), and no ORM hook sees it.
"""

COLUMNS = """company_id, account_id, account_type, partner_id, month, debit, credit, line_count,
             move_id, move_name, uid, origin, happened_at"""

# Keep the partner only where people ask per partner: what customers owe us, what we owe suppliers.
# With the partner on every account the table grew to half the size of the journal itself, and a
# summary of that size saves nothing. {line} is a journal item, {account} its account.
PARTNER = "CASE WHEN {account}.account_type IN ('asset_receivable', 'liability_payable') THEN {line}.partner_id END"
PARTNER_OLD = PARTNER.format(line='o', account='oa')
PARTNER_NEW = PARTNER.format(line='n', account='na')

CREATE_CAPTURE = f"""
CREATE OR REPLACE FUNCTION perf_live_capture() RETURNS trigger LANGUAGE plpgsql AS $body$
DECLARE
    program varchar := regexp_replace(current_setting('application_name'), '^odoo-[0-9]+$', 'odoo');
    moment timestamp := now() AT TIME ZONE 'UTC';
BEGIN
    IF to_regclass('perf_live_pending') IS NULL THEN
        RETURN NULL;       -- someone dropped the table by hand: never block a posting for that
    END IF;
    -- uid: the ORM stamps write_date with the start of its transaction. A row whose write_date is
    -- older was changed by plain SQL, and its write_uid is only the previous person: better an
    -- empty user than the wrong one.
    -- account_type and move_name are copied as text: the account can be merged away and the entry
    -- deleted later, and the log must still be able to say what it was about.
    IF TG_OP = 'INSERT' THEN
        INSERT INTO perf_live_pending ({COLUMNS})
        SELECT n.company_id, n.account_id, na.account_type, {PARTNER_NEW}, date_trunc('month', n.date)::date,
               n.debit, n.credit, 1, n.move_id, n.move_name,
               CASE WHEN n.write_date = moment THEN n.write_uid END, program, moment
          FROM new_rows n LEFT JOIN account_account na ON na.id = n.account_id
         WHERE n.parent_state = 'posted' AND n.account_id IS NOT NULL;
    ELSIF TG_OP = 'DELETE' THEN
        INSERT INTO perf_live_pending ({COLUMNS})
        SELECT o.company_id, o.account_id, oa.account_type, {PARTNER_OLD}, date_trunc('month', o.date)::date,
               -o.debit, -o.credit, -1, o.move_id, o.move_name, NULL, program, moment
          FROM old_rows o LEFT JOIN account_account oa ON oa.id = o.account_id
         WHERE o.parent_state = 'posted' AND o.account_id IS NOT NULL;
    ELSE
        -- Most updates of a journal item (reconciliation, for one) change nothing we total:
        -- the IS DISTINCT FROM test drops them.
        INSERT INTO perf_live_pending ({COLUMNS})
        SELECT v.company_id, v.account_id, v.account_type, v.partner_id, v.month,
               v.sign * v.debit, v.sign * v.credit, v.sign, v.move_id, v.move_name,
               CASE WHEN n.write_date = moment THEN n.write_uid END, program, moment
          FROM old_rows o
          JOIN new_rows n ON n.id = o.id
          LEFT JOIN account_account oa ON oa.id = o.account_id
          LEFT JOIN account_account na ON na.id = n.account_id
         CROSS JOIN LATERAL (VALUES
               (-1, o.company_id, o.account_id, oa.account_type, {PARTNER_OLD}, date_trunc('month', o.date)::date,
                o.debit, o.credit, o.move_id, o.move_name, o.parent_state),
               (1, n.company_id, n.account_id, na.account_type, {PARTNER_NEW}, date_trunc('month', n.date)::date,
                n.debit, n.credit, n.move_id, n.move_name, n.parent_state)
               ) AS v(sign, company_id, account_id, account_type, partner_id, month, debit, credit, move_id, move_name, state)
         WHERE v.state = 'posted' AND v.account_id IS NOT NULL
           AND (o.company_id, o.account_id, {PARTNER_OLD}, date_trunc('month', o.date),
                o.debit, o.credit, o.parent_state)
               IS DISTINCT FROM
               (n.company_id, n.account_id, {PARTNER_NEW}, date_trunc('month', n.date),
                n.debit, n.credit, n.parent_state);
    END IF;
    RETURN NULL;
END $body$;

DROP TRIGGER IF EXISTS perf_live_insert ON account_move_line;
DROP TRIGGER IF EXISTS perf_live_update ON account_move_line;
DROP TRIGGER IF EXISTS perf_live_delete ON account_move_line;
CREATE TRIGGER perf_live_insert AFTER INSERT ON account_move_line
    REFERENCING NEW TABLE AS new_rows
    FOR EACH STATEMENT EXECUTE FUNCTION perf_live_capture();
CREATE TRIGGER perf_live_update AFTER UPDATE ON account_move_line
    REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows
    FOR EACH STATEMENT EXECUTE FUNCTION perf_live_capture();
CREATE TRIGGER perf_live_delete AFTER DELETE ON account_move_line
    REFERENCING OLD TABLE AS old_rows
    FOR EACH STATEMENT EXECUTE FUNCTION perf_live_capture();
"""

DROP_CAPTURE = """
DROP TRIGGER IF EXISTS perf_live_insert ON account_move_line;
DROP TRIGGER IF EXISTS perf_live_update ON account_move_line;
DROP TRIGGER IF EXISTS perf_live_delete ON account_move_line;
DROP FUNCTION IF EXISTS perf_live_capture();
"""
