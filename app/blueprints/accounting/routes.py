import os
import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from app.billing.access import org_has_feature

from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file, current_app
from flask_login import login_required, current_user

from app.extensions import db
from app.decorators import admin_required
from app.models.accounting import (
    Account, Funder, Project, ProjectBudgetLine, JournalEntry, JournalLine, JournalAttachment,
    ProjectExpense, validate_fund_restriction, validate_project_budget, bank_overdraft_warning,
    ACCOUNT_TYPES, CURRENCIES, org_currencies,
)
from app.models.audit import record_audit
from app.models.assets import FixedAsset
from app.models.payroll import Employee, PayrollRun
from app.reports.pdf_export import generate_report_pdf
from app.reports.excel_export import generate_report_excel
from app.attachments import save_attachment, delete_attachment_file, attachment_path, AttachmentError

accounting_bp = Blueprint("accounting", __name__)


def _parse_uuid(val):
    if not val:
        return None
    if isinstance(val, uuid.UUID):
        return val
    try:
        return uuid.UUID(str(val))
    except (ValueError, AttributeError):
        return None

# ---------------------------------------------------------------------------
# Balance helpers
#
# These deliberately do NOT filter by organization_id themselves — RLS
# does that at the database level once the tenant context is set (see
# app/__init__.py: set_tenant, applied in before_request). That's the
# whole point of using RLS for these tables rather than hand-filtering
# everywhere the way users.py has to.
# ---------------------------------------------------------------------------

def _as_of_query(base_query, as_of):
    """Restricts a JournalLine query to lines whose entry is dated on or
    before as_of -- used for point-in-time reports (Trial Balance,
    Balance Sheet). as_of=None means all-time (unchanged prior behavior)."""
    if as_of is None:
        return base_query
    return base_query.join(JournalEntry, JournalLine.entry_id == JournalEntry.id) \
                      .filter(JournalEntry.entry_date <= as_of)


def _range_query(base_query, start, end):
    """Restricts a JournalLine query to lines whose entry falls within
    [start, end] inclusive -- used for flow reports (Income Statement,
    By-Project). Both None means all-time (unchanged prior behavior)."""
    if start is None and end is None:
        return base_query
    q = base_query.join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
    if start is not None:
        q = q.filter(JournalEntry.entry_date >= start)
    if end is not None:
        q = q.filter(JournalEntry.entry_date <= end)
    return q


def _prior_year_date(d):
    """Same calendar date one year earlier. Feb 29 falls back to Feb 28
    when the prior year isn't a leap year."""
    try:
        return d.replace(year=d.year - 1)
    except ValueError:
        return d.replace(year=d.year - 1, day=28)


def account_balance(account, as_of=None):
    """Signed native-currency balance (not converted) — per-account display.
    as_of=None (default) is the all-time balance; pass a date for the
    balance as it stood at the end of that day."""
    lines = _as_of_query(JournalLine.query.filter_by(account_id=account.id), as_of).all()
    debit = sum(l.debit for l in lines)
    credit = sum(l.credit for l in lines)
    return (debit - credit) if account.normal_side == "debit" else (credit - debit)


def account_balance_base(account, as_of=None):
    """Signed balance converted to the base currency (NGN) — use for
    anything that rolls up across accounts. as_of=None is all-time."""
    lines = _as_of_query(JournalLine.query.filter_by(account_id=account.id), as_of).all()
    debit = sum(l.debit_base for l in lines)
    credit = sum(l.credit_base for l in lines)
    return (debit - credit) if account.normal_side == "debit" else (credit - debit)


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

def _monthly_trend(bank_accounts, n_months=6):
    """Income, expense and cash-position series for the trailing n_months
    (oldest first), for the Dashboard's trend chart. Cash is an as-of
    snapshot at each month's end (a point-in-time balance); income/expense
    are flows summed within each month, matching how the rest of the app
    already distinguishes point-in-time (Trial Balance/Balance Sheet)
    from flow (Income Statement) figures via _as_of_query/_range_query."""
    from calendar import monthrange

    months = []
    y, m = date.today().year, date.today().month
    for _ in range(n_months):
        months.append((y, m))
        m -= 1
        if m == 0:
            m, y = 12, y - 1
    months.reverse()

    labels, income_series, expense_series, cash_series = [], [], [], []
    for (y, m) in months:
        start = date(y, m, 1)
        end = date(y, m, monthrange(y, m)[1])
        labels.append(start.strftime("%b %Y"))

        lines = _range_query(JournalLine.query.join(Account), start, end) \
            .filter(Account.type.in_(["Income", "Expense"])).all()
        inc = sum(l.credit_base - l.debit_base for l in lines if l.account.type == "Income")
        exp = sum(l.debit_base - l.credit_base for l in lines if l.account.type == "Expense")
        income_series.append(round(inc, 2))
        expense_series.append(round(exp, 2))

        cash = sum(account_balance_base(a, as_of=end) for a in bank_accounts)
        cash_series.append(round(cash, 2))

    return {"labels": labels, "income": income_series, "expense": expense_series, "cash": cash_series}


@accounting_bp.route("/dashboard")
@login_required
def dashboard():
    accounts = Account.query.all()
    balances_base = {a.id: account_balance_base(a) for a in accounts}

    bank_accounts = [a for a in accounts if a.is_cash_or_bank and a.active]
    cash_balance = sum(balances_base.get(a.id, 0) for a in bank_accounts)
    bank_breakdown = [
        {"account": a, "native_balance": account_balance(a), "base_balance": balances_base.get(a.id, 0)}
        for a in bank_accounts
    ]

    total_income = sum(balances_base.get(a.id, 0) for a in accounts if a.type == "Income")
    total_expense = sum(balances_base.get(a.id, 0) for a in accounts if a.type == "Expense")

    # Top expense categories (all-time), for the "where the money goes"
    # donut -- capped at 8 slices so a large chart of accounts doesn't
    # produce an unreadable legend; anything beyond that is lumped in.
    expense_rows = sorted(
        ((a.name, balances_base.get(a.id, 0)) for a in accounts if a.type == "Expense" and balances_base.get(a.id, 0) > 0.01),
        key=lambda row: -row[1],
    )
    if len(expense_rows) > 8:
        other_total = sum(v for _, v in expense_rows[8:])
        expense_rows = expense_rows[:8] + [("Other", other_total)]
    expense_breakdown = {"labels": [r[0] for r in expense_rows], "values": [round(r[1], 2) for r in expense_rows]}

    # Accounts Payable / Accounts Receivable snapshot for the "money owed
    # to you vs money you owe" comparison -- these are the control
    # accounts themselves, so the figure reflects EVERY posting that
    # touched them (Invoices/Bills, but also a manual journal entry or a
    # fixed asset bought "on payable"), not just rows in those tables.
    ar_account = next((a for a in accounts if a.code == "2300"), None)
    ap_account = next((a for a in accounts if a.code == "2000"), None)
    receivables = balances_base.get(ar_account.id, 0) if ar_account else 0
    payables = balances_base.get(ap_account.id, 0) if ap_account else 0

    trend = _monthly_trend(bank_accounts)

    projects = Project.query.filter_by(active=True).all()
    project_summaries = []
    for p in projects:
        p_lines = JournalLine.query.filter_by(project_id=p.id).all()
        inc = sum(l.credit_base - l.debit_base for l in p_lines if l.account.type == "Income")
        exp = sum(l.debit_base - l.credit_base for l in p_lines if l.account.type == "Expense")
        project_summaries.append({
            "project": p, "income": inc, "expense": exp, "net": inc - exp,
            "budget": p.budget or 0,
            "budget_used_pct": round((exp / p.budget) * 100, 1) if p.budget else None,
        })

    recent_entries = (
        JournalEntry.query.order_by(JournalEntry.entry_date.desc(), JournalEntry.created_at.desc())
        .limit(8).all()
    )

    asset_count = FixedAsset.query.filter(FixedAsset.status != "Disposed").count()
    total_nbv = sum(a.net_book_value() for a in FixedAsset.query.filter(FixedAsset.status != "Disposed").all())
    employee_count = Employee.query.filter_by(active=True).count()
    latest_payroll = PayrollRun.query.order_by(PayrollRun.period_year.desc(), PayrollRun.period_month.desc()).first()

    return render_template(
        "accounting/dashboard.html", cash_balance=cash_balance, total_income=total_income,
        total_expense=total_expense, project_summaries=project_summaries,
        recent_entries=recent_entries, bank_breakdown=bank_breakdown,
        asset_count=asset_count, total_nbv=total_nbv,
        employee_count=employee_count, latest_payroll=latest_payroll,
        trend=trend, expense_breakdown=expense_breakdown,
        receivables=receivables, payables=payables,
    )


# ---------------------------------------------------------------------------
# Chart of Accounts
# ---------------------------------------------------------------------------

def _suggest_next_account_code(org_id, code):
    """Given an already-used numeric account code (e.g. '1510'), return the
    next unused sequential code within the organisation (e.g. '1511')."""
    existing_codes = {
        a.code for a in Account.query.filter_by(organization_id=org_id).all()
    }
    if code.isdigit():
        num = int(code)
        width = len(code)
        for step in range(1, 500):
            cand = str(num + step).zfill(width)
            if cand not in existing_codes:
                return cand
    return f"{code}-2"


@accounting_bp.route("/accounts")
@login_required
def accounts_list():
    org_id = current_user.organization_id
    accounts = Account.query.filter_by(organization_id=org_id).order_by(Account.code).all()
    grouped = defaultdict(list)
    balances = {}
    code_counts = defaultdict(int)
    for a in accounts:
        code_counts[a.code] += 1
        grouped[a.type].append(a)
        balances[a.id] = account_balance(a)
    duplicate_codes = {c for c, cnt in code_counts.items() if cnt > 1}
    return render_template(
        "accounting/accounts.html",
        grouped=grouped,
        types=ACCOUNT_TYPES,
        balances=balances,
        duplicate_codes=duplicate_codes,
    )


@accounting_bp.route("/accounts/new", methods=["GET", "POST"])
@login_required
@admin_required
def account_new():
    org = current_user.organization
    org_id = org.id
    base_cur = org.currency_code
    allowed_cur = org_currencies(org)
    if request.method == "POST":
        code = request.form["code"].strip()
        name = request.form["name"].strip()
        type_ = request.form["type"]
        contra = bool(request.form.get("contra"))
        currency = (request.form.get("currency") or base_cur).strip().upper()
        if currency not in allowed_cur:
            flash(f"Currency '{currency}' is not available for this organisation. Choose from {', '.join(allowed_cur.keys())}.", "error")
            return render_template("accounting/account_form.html", types=ACCOUNT_TYPES, currencies=allowed_cur)
        if currency != base_cur and not org_has_feature(org_id, "multi_currency"):
            flash("Foreign-currency accounts are included in the Organisation plan.", "error")
            return render_template("accounting/account_form.html", types=ACCOUNT_TYPES, currencies=allowed_cur)
        is_cash_or_bank = bool(request.form.get("is_cash_or_bank"))
        account_number = request.form.get("account_number", "").strip() or None
        bank_branch = request.form.get("bank_branch", "").strip() or None

        existing_code = Account.query.filter_by(organization_id=org_id, code=code).first()
        same_name_same_cur = Account.query.filter(
            Account.organization_id == org_id,
            db.func.lower(Account.name) == name.lower(),
            Account.currency == currency,
        ).first()

        if existing_code:
            suggested = _suggest_next_account_code(org_id, code)
            flash(
                f"Duplicate account code '{code}': already assigned to '{existing_code.name}' ({existing_code.currency}). "
                f"Each account — including separate currency accounts — must have a unique code (for example, {suggested}).",
                "error",
            )
        elif same_name_same_cur:
            flash(
                f"An account named '{same_name_same_cur.name}' in {currency} already exists (code {same_name_same_cur.code}).",
                "error",
            )
        else:
            acct = Account(
                organization_id=org_id,
                code=code, name=name, type=type_, contra=contra,
                currency=currency, is_cash_or_bank=is_cash_or_bank,
                account_number=account_number, bank_branch=bank_branch,
            )
            db.session.add(acct)
            db.session.flush()
            record_audit(
                "Accounting", "account_created",
                entity_type="Account", entity_id=acct.id, entity_label=f"{acct.code} {acct.name}",
                details=f"Created {acct.type} account {acct.code} {acct.name} ({acct.currency}).",
            )
            db.session.commit()
            flash("Account created.", "success")
            return redirect(url_for("accounting.accounts_list"))
    return render_template("accounting/account_form.html", types=ACCOUNT_TYPES, currencies=allowed_cur)


@accounting_bp.route("/accounts/<uuid:account_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def account_edit(account_id):
    org = current_user.organization
    org_id = org.id
    allowed_cur = org_currencies(org)
    account = Account.query.filter_by(id=account_id, organization_id=org_id).first_or_404()
    if request.method == "POST":
        new_code = request.form["code"].strip()
        new_name = request.form["name"].strip()
        base_cur = org.currency_code
        new_currency = (request.form.get("currency") or base_cur).strip().upper()
        if new_currency not in allowed_cur:
            flash(f"Currency '{new_currency}' is not available for this organisation. Choose from {', '.join(allowed_cur.keys())}.", "error")
            return render_template("accounting/account_form.html", types=ACCOUNT_TYPES, currencies=allowed_cur, account=account)

        existing_code = (
            Account.query.filter_by(organization_id=org_id, code=new_code).first()
            if new_code != account.code else None
        )
        if existing_code and existing_code.id != account.id:
            suggested = _suggest_next_account_code(org_id, new_code)
            flash(
                f"Duplicate account code '{new_code}': already assigned to '{existing_code.name}' ({existing_code.currency}). "
                f"Choose a distinct code such as {suggested}.",
                "error",
            )
            return render_template("accounting/account_form.html", types=ACCOUNT_TYPES, currencies=allowed_cur, account=account)

        same_name_same_cur = Account.query.filter(
            Account.organization_id == org_id,
            Account.id != account.id,
            db.func.lower(Account.name) == new_name.lower(),
            Account.currency == new_currency,
        ).first()
        if same_name_same_cur:
            flash(
                f"Another account named '{same_name_same_cur.name}' in {new_currency} already exists (code {same_name_same_cur.code}).",
                "error",
            )
            return render_template("accounting/account_form.html", types=ACCOUNT_TYPES, currencies=allowed_cur, account=account)

        if new_currency not in (base_cur, account.currency) and not org_has_feature(org_id, "multi_currency"):
            flash("Foreign-currency accounts are included in the Organisation plan.", "error")
            return render_template("accounting/account_form.html", types=ACCOUNT_TYPES, currencies=allowed_cur, account=account)

        account.code = new_code
        account.name = new_name
        account.type = request.form["type"]
        account.contra = bool(request.form.get("contra"))
        account.currency = new_currency
        account.is_cash_or_bank = bool(request.form.get("is_cash_or_bank"))
        account.account_number = request.form.get("account_number", "").strip() or None
        account.bank_branch = request.form.get("bank_branch", "").strip() or None
        record_audit(
            "Accounting", "account_updated",
            entity_type="Account", entity_id=account.id, entity_label=f"{account.code} {account.name}",
            details=f"Updated account {account.code} {account.name} ({account.currency}).",
        )
        db.session.commit()
        flash("Account updated.", "success")
        return redirect(url_for("accounting.accounts_list"))
    return render_template("accounting/account_form.html", types=ACCOUNT_TYPES, currencies=allowed_cur, account=account)


# ---------------------------------------------------------------------------
# Funders & Projects
# ---------------------------------------------------------------------------

@accounting_bp.route("/funders", methods=["GET", "POST"])
@login_required
def funders():
    org = current_user.organization
    base_cur = org.currency_code
    allowed_cur = org_currencies(org)
    if request.method == "POST":
        name = request.form["name"].strip()
        code = request.form.get("code", "").strip() or None
        notes = request.form.get("notes", "").strip()
        is_restricted = bool(request.form.get("is_restricted"))
        restricted_purpose = request.form.get("restricted_purpose", "").strip() or None
        grant_amount = float(request.form.get("grant_amount") or 0)
        currency = (request.form.get("currency") or base_cur).strip().upper()
        if currency not in allowed_cur:
            flash(f"Currency '{currency}' is not available for this organisation. Choose from {', '.join(allowed_cur.keys())}.", "error")
            all_funders = Funder.query.order_by(Funder.name).all()
            return render_template("accounting/funders.html", funders=all_funders, currencies=allowed_cur)
        if currency == base_cur:
            exchange_rate = 1.0
        else:
            exchange_rate = float(request.form.get("exchange_rate") or 0)
            if exchange_rate <= 0:
                flash(f"Enter the exchange rate from {currency} to {base_cur} (e.g. 1 {currency} = ? {base_cur}).", "error")
                all_funders = Funder.query.order_by(Funder.name).all()
                return render_template("accounting/funders.html", funders=all_funders, currencies=allowed_cur)
        if name and not Funder.query.filter_by(name=name).first():
            db.session.add(Funder(
                organization_id=current_user.organization_id,
                code=code,
                name=name,
                notes=notes,
                is_restricted=is_restricted,
                restricted_purpose=restricted_purpose,
                grant_amount=grant_amount,
                currency=currency,
                exchange_rate=exchange_rate,
            ))
            db.session.commit()
            flash("Funder added.", "success")
        return redirect(url_for("accounting.funders"))
    all_funders = Funder.query.order_by(Funder.name).all()
    return render_template("accounting/funders.html", funders=all_funders, currencies=allowed_cur)


@accounting_bp.route("/funders/<uuid:funder_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def funder_edit(funder_id):
    funder = Funder.query.filter_by(id=funder_id).first_or_404()
    org = current_user.organization
    base_cur = org.currency_code
    allowed_cur = org_currencies(org)
    if request.method == "POST":
        currency = (request.form.get("currency") or base_cur).strip().upper()
        if currency not in allowed_cur:
            flash(f"Currency '{currency}' is not available for this organisation. Choose from {', '.join(allowed_cur.keys())}.", "error")
            return render_template("accounting/funder_edit.html", funder=funder, currencies=allowed_cur)
        if currency == base_cur:
            exchange_rate = 1.0
        else:
            exchange_rate = float(request.form.get("exchange_rate") or 0)
            if exchange_rate <= 0:
                flash(f"Enter the exchange rate from {currency} to {base_cur}.", "error")
                return render_template("accounting/funder_edit.html", funder=funder, currencies=allowed_cur)
        funder.code = request.form.get("code", "").strip() or None
        funder.name = request.form["name"].strip()
        funder.notes = request.form.get("notes", "").strip()
        funder.is_restricted = bool(request.form.get("is_restricted"))
        funder.restricted_purpose = request.form.get("restricted_purpose", "").strip() or None
        funder.grant_amount = float(request.form.get("grant_amount") or 0)
        funder.currency = currency
        funder.exchange_rate = exchange_rate
        db.session.commit()
        flash("Funder updated.", "success")
        return redirect(url_for("accounting.funders"))
    return render_template("accounting/funder_edit.html", funder=funder, currencies=allowed_cur)


@accounting_bp.route("/projects", methods=["GET", "POST"])
@login_required
def projects():
    if request.method == "POST":
        name = request.form["name"].strip()
        funder_id = _parse_uuid(request.form.get("funder_id"))
        purpose = request.form.get("purpose", "").strip() or None
        is_restricted = bool(request.form.get("is_restricted")) or bool(funder_id and Funder.query.filter_by(id=funder_id, is_restricted=True).first())
        budget = float(request.form.get("budget") or 0)
        start_date = request.form.get("start_date") or None
        end_date = request.form.get("end_date") or None
        p = Project(
            organization_id=current_user.organization_id,
            name=name, funder_id=funder_id, purpose=purpose, is_restricted=is_restricted,
            budget=budget,
            start_date=datetime.strptime(start_date, "%Y-%m-%d").date() if start_date else None,
            end_date=datetime.strptime(end_date, "%Y-%m-%d").date() if end_date else None,
        )
        db.session.add(p)
        db.session.commit()
        flash("Project added.", "success")
        return redirect(url_for("accounting.projects"))
    all_projects = Project.query.order_by(Project.name).all()
    all_funders = Funder.query.order_by(Funder.name).all()
    return render_template("accounting/projects.html", projects=all_projects, funders=all_funders)


@accounting_bp.route("/projects/<uuid:project_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def project_edit(project_id):
    project = Project.query.filter_by(id=project_id).first_or_404()
    all_funders = Funder.query.order_by(Funder.name).all()
    expense_accounts = Account.query.filter_by(type="Expense", active=True).order_by(Account.code).all()
    if request.method == "POST":
        project.name = request.form["name"].strip()
        project.funder_id = _parse_uuid(request.form.get("funder_id"))
        project.purpose = request.form.get("purpose", "").strip() or None
        project.is_restricted = bool(request.form.get("is_restricted"))
        project.budget = float(request.form.get("budget") or 0)
        start_date = request.form.get("start_date") or None
        end_date = request.form.get("end_date") or None
        project.start_date = datetime.strptime(start_date, "%Y-%m-%d").date() if start_date else None
        project.end_date = datetime.strptime(end_date, "%Y-%m-%d").date() if end_date else None
        project.active = bool(request.form.get("active"))

        # Optional per-account budget lines
        budget_account_ids = request.form.getlist("budget_account_id[]")
        budget_amounts = request.form.getlist("budget_amount[]")
        if budget_account_ids:
            ProjectBudgetLine.query.filter_by(project_id=project.id).delete()
            seen_accts = set()
            for acct_raw, amt_raw in zip(budget_account_ids, budget_amounts):
                acct_uuid = _parse_uuid(acct_raw)
                amt_val = round(float(amt_raw or 0), 2)
                if acct_uuid and amt_val > 0 and acct_uuid not in seen_accts:
                    seen_accts.add(acct_uuid)
                    db.session.add(ProjectBudgetLine(
                        organization_id=current_user.organization_id,
                        project_id=project.id,
                        account_id=acct_uuid,
                        allocated_amount=amt_val,
                    ))

        db.session.commit()
        flash("Project updated.", "success")
        return redirect(url_for("accounting.projects"))
    return render_template(
        "accounting/project_edit.html",
        project=project,
        funders=all_funders,
        expense_accounts=expense_accounts,
    )


# ---------------------------------------------------------------------------
# Project Expenses & Restricted Fund Controls (DEF-002 / Requirement B-01)
# ---------------------------------------------------------------------------

def _post_project_expense_journal(expense):
    """Creates and persists the balanced JournalEntry for a validated or
    override-approved ProjectExpense, linking funder_id and project_id."""
    org_id = expense.organization_id
    memo = expense.description
    if expense.is_restriction_override or expense.is_budget_override:
        memo = f"[OVERRIDE APPROVED] {memo}"

    exp_line = JournalLine(
        organization_id=org_id,
        account_id=expense.expense_account_id,
        project_id=expense.project_id,
        funder_id=expense.funder_id,
        debit=expense.amount,
        credit=0.0,
        description=memo,
    )
    pay_line = JournalLine(
        organization_id=org_id,
        account_id=expense.payment_account_id,
        project_id=expense.project_id,
        funder_id=expense.funder_id,
        debit=0.0,
        credit=expense.amount,
        description=memo,
    )
    entry = JournalEntry(
        organization_id=org_id,
        entry_date=expense.expense_date,
        memo=memo,
        reference=expense.reference or "PRJ-EXP",
        source="project_expense",
        created_by=expense.preparer_id,
        lines=[exp_line, pay_line],
    )
    db.session.add(entry)
    db.session.flush()
    expense.journal_entry_id = entry.id
    return entry


@accounting_bp.route("/projects/expenses")
@login_required
def project_expenses_list():
    pending_overrides = (
        ProjectExpense.query.filter_by(status="pending_override_approval")
        .order_by(ProjectExpense.created_at.desc())
        .all()
    )
    expenses = (
        ProjectExpense.query.filter(ProjectExpense.status != "pending_override_approval")
        .order_by(ProjectExpense.expense_date.desc(), ProjectExpense.created_at.desc())
        .limit(50)
        .all()
    )
    all_funders = Funder.query.order_by(Funder.name).all()
    return render_template(
        "accounting/project_expenses.html",
        pending_overrides=pending_overrides,
        expenses=expenses,
        funders=all_funders,
    )


@accounting_bp.route("/projects/expenses/new", methods=["GET", "POST"])
@login_required
def project_expense_new():
    all_projects = Project.query.filter_by(active=True).order_by(Project.name).all()
    all_funders = Funder.query.order_by(Funder.name).all()
    expense_accounts = Account.query.filter_by(type="Expense", active=True).order_by(Account.code).all()
    payment_accounts = Account.query.filter_by(is_cash_or_bank=True, active=True).order_by(Account.code).all()

    if request.method == "POST":
        project_id = _parse_uuid(request.form.get("project_id"))
        funder_id = _parse_uuid(request.form.get("funder_id"))
        expense_account_id = _parse_uuid(request.form.get("expense_account_id"))
        payment_account_id = _parse_uuid(request.form.get("payment_account_id"))
        expense_date_raw = request.form.get("expense_date") or date.today().isoformat()
        expense_date = datetime.strptime(expense_date_raw, "%Y-%m-%d").date()
        amount = round(float(request.form.get("amount") or 0), 2)
        description = request.form.get("description", "").strip()
        reference = request.form.get("reference", "").strip() or None
        request_override = bool(request.form.get("request_override"))
        override_reason = request.form.get("override_reason", "").strip() or None

        project = Project.query.filter_by(id=project_id).first() if project_id else None
        funder = Funder.query.filter_by(id=funder_id).first() if funder_id else None

        if not project or not expense_account_id or not payment_account_id or amount <= 0 or not description:
            flash("Enter project, expense account, payment account, positive amount, and description.", "error")
            return render_template(
                "accounting/project_expense_form.html",
                projects=all_projects, funders=all_funders,
                expense_accounts=expense_accounts, payment_accounts=payment_accounts,
                today=date.today().isoformat(),
            )

        effective_funder_id = funder.id if funder else project.funder_id
        fund_ok, fund_violation_msg = validate_fund_restriction(funder, project)
        budget_ok, deficit, remaining, budget_violation_msg = validate_project_budget(project, expense_account_id, amount)

        if not fund_ok or not budget_ok:
            # Pre-posting controls (DEF-002 / B-01 and DEF-003 / C-02):
            # Block or escalate BEFORE creating any JournalEntry so neither restricted
            # fund balance nor project/line remaining budget is silently exceeded.
            violations = []
            req_tags = []
            if not fund_ok:
                req_tags.append("Requirement B-01")
                violations.append(fund_violation_msg)
            if not budget_ok:
                req_tags.append("Requirement C-02")
                violations.append(budget_violation_msg)
            combined_msg = " ".join(violations)
            tag_label = " & ".join(req_tags)

            if not request_override or not override_reason:
                flash(
                    f"Blocked ({tag_label}): {combined_msg} "
                    "To escalate for an exception, check 'Request Override' and provide a documented justification for independent approval.",
                    "error",
                )
                return render_template(
                    "accounting/project_expense_form.html",
                    projects=all_projects, funders=all_funders,
                    expense_accounts=expense_accounts, payment_accounts=payment_accounts,
                    today=date.today().isoformat(),
                    selected_project_id=str(project.id),
                    selected_funder_id=str(funder.id) if funder else "",
                    violation_warning=combined_msg,
                )

            # Escalate for independent approver sign-off; DO NOT post to JournalEntry yet!
            expense = ProjectExpense(
                organization_id=current_user.organization_id,
                project_id=project.id,
                funder_id=effective_funder_id,
                expense_account_id=expense_account_id,
                payment_account_id=payment_account_id,
                expense_date=expense_date,
                amount=amount,
                description=description,
                reference=reference,
                status="pending_override_approval",
                is_restriction_override=(not fund_ok),
                is_budget_override=(not budget_ok),
                violation_reason=combined_msg,
                override_reason=override_reason,
                preparer_id=current_user.id,
            )
            db.session.add(expense)
            db.session.commit()
            flash(
                f"Expense escalated for independent override approval ({tag_label}): {combined_msg} "
                "The expense has not posted and the budget/fund balance remains unchanged until approved.",
                "warning",
            )
            return redirect(url_for("accounting.project_expenses_list"))

        # Valid charge — post immediately to General Ledger
        expense = ProjectExpense(
            organization_id=current_user.organization_id,
            project_id=project.id,
            funder_id=effective_funder_id,
            expense_account_id=expense_account_id,
            payment_account_id=payment_account_id,
            expense_date=expense_date,
            amount=amount,
            description=description,
            reference=reference,
            status="posted",
            is_restriction_override=False,
            is_budget_override=False,
            preparer_id=current_user.id,
        )
        db.session.add(expense)
        db.session.flush()
        _post_project_expense_journal(expense)
        db.session.commit()
        flash("Project expense posted to the journal.", "success")
        pay_acct = Account.query.filter_by(id=payment_account_id).first()
        od_warn = bank_overdraft_warning(pay_acct)
        if od_warn:
            flash(od_warn, "warning")
        return redirect(url_for("accounting.project_expenses_list"))

    return render_template(
        "accounting/project_expense_form.html",
        projects=all_projects, funders=all_funders,
        expense_accounts=expense_accounts, payment_accounts=payment_accounts,
        today=date.today().isoformat(),
    )


@accounting_bp.route("/projects/expenses/<uuid:expense_id>/approve-override", methods=["POST"])
@login_required
def approve_expense_override(expense_id):
    """Dual-control override sign-off for a restricted-fund exception."""
    expense = ProjectExpense.query.filter_by(id=expense_id).first_or_404()
    if expense.status != "pending_override_approval":
        flash("This expense is not pending override approval.", "error")
        return redirect(url_for("accounting.project_expenses_list"))

    if expense.preparer_id == current_user.id:
        flash("Dual control violation: Preparer cannot approve their own restricted fund override.", "error")
        return redirect(url_for("accounting.project_expenses_list"))

    if not (current_user.is_finance_manager or current_user.is_director or current_user.is_admin):
        flash("Unauthorized: Only a Finance Manager, Director, or Admin can approve a restricted fund override.", "error")
        return redirect(url_for("accounting.project_expenses_list"))

    expense.status = "approved_override"
    expense.approver_id = current_user.id
    expense.approved_at = datetime.utcnow()
    _post_project_expense_journal(expense)
    db.session.commit()
    flash(
        f"Restriction override approved by {current_user.full_name or current_user.username} and posted to the journal.",
        "success",
    )
    return redirect(url_for("accounting.project_expenses_list"))


@accounting_bp.route("/projects/expenses/<uuid:expense_id>/reject-override", methods=["POST"])
@login_required
def reject_expense_override(expense_id):
    """Rejects a restricted-fund override request; fund balance stays unchanged."""
    expense = ProjectExpense.query.filter_by(id=expense_id).first_or_404()
    if expense.status != "pending_override_approval":
        flash("This expense is not pending override approval.", "error")
        return redirect(url_for("accounting.project_expenses_list"))

    if expense.preparer_id == current_user.id:
        flash("Dual control violation: Preparer cannot reject their own override submission.", "error")
        return redirect(url_for("accounting.project_expenses_list"))

    if not (current_user.is_finance_manager or current_user.is_director or current_user.is_admin):
        flash("Unauthorized: Only an independent reviewer can reject a restricted fund override.", "error")
        return redirect(url_for("accounting.project_expenses_list"))

    expense.status = "rejected"
    expense.approver_id = current_user.id
    expense.approved_at = datetime.utcnow()
    db.session.commit()
    flash("Restricted fund override rejected. Fund balance remains unchanged.", "info")
    return redirect(url_for("accounting.project_expenses_list"))


# ---------------------------------------------------------------------------
# Journal Entries
# ---------------------------------------------------------------------------

@accounting_bp.route("/journal")
@login_required
def journal_list():
    query = JournalEntry.query.order_by(JournalEntry.entry_date.desc(), JournalEntry.created_at.desc())

    start_raw = request.args.get("start", "").strip()
    end_raw = request.args.get("end", "").strip()
    start = end = None
    try:
        if start_raw:
            start = datetime.strptime(start_raw, "%Y-%m-%d").date()
            query = query.filter(JournalEntry.entry_date >= start)
    except ValueError:
        start_raw = ""
    try:
        if end_raw:
            end = datetime.strptime(end_raw, "%Y-%m-%d").date()
            query = query.filter(JournalEntry.entry_date <= end)
    except ValueError:
        end_raw = ""

    page = request.args.get("page", 1, type=int)
    if page < 1:
        page = 1
    pagination = query.paginate(page=page, per_page=25, error_out=False)

    return render_template(
        "accounting/journal.html",
        entries=pagination.items,
        pagination=pagination,
        start=start_raw,
        end=end_raw,
    )


@accounting_bp.route("/journal/new", methods=["GET", "POST"])
@login_required
def journal_new():
    accounts = Account.query.filter_by(active=True).order_by(Account.code).all()
    all_projects = Project.query.filter_by(active=True).order_by(Project.name).all()
    all_funders = Funder.query.order_by(Funder.name).all()
    accounts_by_id = {str(a.id): a for a in accounts}
    projects_by_id = {str(p.id): p for p in all_projects}
    funders_by_id = {str(f.id): f for f in all_funders}

    if request.method == "POST":
        entry_date = datetime.strptime(request.form["entry_date"], "%Y-%m-%d").date()
        lock_err = current_user.organization.period_lock_error(entry_date)
        if lock_err:
            flash(lock_err, "error")
            return render_template("accounting/journal_form.html", accounts=accounts, projects=all_projects,
                                   funders=all_funders, today=date.today().isoformat())
        memo = request.form.get("memo", "").strip()
        reference = request.form.get("reference", "").strip()

        account_ids = request.form.getlist("account_id[]")
        project_ids = request.form.getlist("project_id[]")
        funder_ids = request.form.getlist("funder_id[]") or ([""] * len(account_ids))
        debits = request.form.getlist("debit[]")
        credits = request.form.getlist("credit[]")
        rates = request.form.getlist("exchange_rate[]")
        descriptions = request.form.getlist("description[]")

        lines = []
        total_debit_base = 0.0
        total_credit_base = 0.0
        project_expense_totals = defaultdict(float)
        line_expense_totals = defaultdict(float)
        error = None
        for acc_id, proj_id, fnd_id, deb, cred, rate, desc in zip(account_ids, project_ids, funder_ids, debits, credits, rates, descriptions):
            if not acc_id:
                continue
            deb_val = float(deb or 0)
            cred_val = float(cred or 0)
            if deb_val == 0 and cred_val == 0:
                continue
            account = accounts_by_id.get(acc_id)
            project = projects_by_id.get(proj_id) if proj_id else None
            funder = funders_by_id.get(fnd_id) if fnd_id else None

            # Requirement B-01 / DEF-002: Validate fund restriction on Expense postings
            if account and account.type == "Expense" and deb_val > 0 and (funder or project):
                is_valid, violation_msg = validate_fund_restriction(funder, project)
                if not is_valid:
                    error = f"Blocked (Requirement B-01): {violation_msg} Use Projects → Expenses to request an approved override."
                    break

            # Base-currency accounts always convert at 1:1 regardless of what was
            # submitted; only a genuinely foreign-currency account's rate
            # is ever used. Full precision kept here (no intermediate
            # rounding of native_amount).
            org = current_user.organization
            base_cur = org.currency_code
            rate_val = 1.0 if (not account or account.currency == base_cur) else float(rate or 0)
            if account and account.currency != base_cur and rate_val <= 0:
                error = f"Enter an exchange rate for {account.name} ({account.currency})."
                break
            deb_base = round(deb_val * rate_val, 2)
            cred_base = round(cred_val * rate_val, 2)
            total_debit_base += deb_base
            total_credit_base += cred_base

            if account and account.type == "Expense" and project and (deb_base - cred_base) > 0:
                net_exp = deb_base - cred_base
                project_expense_totals[project] += net_exp
                line_expense_totals[(project, account.id)] += net_exp

            lines.append(JournalLine(
                organization_id=current_user.organization_id,
                account_id=_parse_uuid(acc_id),
                project_id=_parse_uuid(proj_id),
                funder_id=_parse_uuid(fnd_id) or (project.funder_id if project else None),
                debit=deb_val, credit=cred_val, exchange_rate=rate_val, description=desc,
            ))

        # Requirement C-02 / DEF-003: Pre-posting project & budget-line overspend check
        if not error:
            for (proj, acct_uuid), req_amt in line_expense_totals.items():
                b_ok, _, _, b_msg = validate_project_budget(proj, acct_uuid, round(req_amt, 2))
                if not b_ok:
                    error = f"Blocked (Requirement C-02): {b_msg} Use Projects → Expenses to request a documented override."
                    break
        if not error:
            for proj, req_amt in project_expense_totals.items():
                b_ok, _, _, b_msg = validate_project_budget(proj, None, round(req_amt, 2))
                if not b_ok:
                    error = f"Blocked (Requirement C-02): {b_msg} Use Projects → Expenses to request a documented override."
                    break

        if error:
            flash(error, "error")
        elif len(lines) < 2:
            flash("A journal entry needs at least two lines.", "error")
        elif round(total_debit_base - total_credit_base, 2) != 0:
            org = current_user.organization
            flash(f"Entry is not balanced in {org.currency_name} terms: total debit {org.currency_symbol}{total_debit_base:,.2f} vs total credit {org.currency_symbol}{total_credit_base:,.2f}. "
                  f"If this involves a currency conversion, add a line to Realized Exchange Gain/Loss for the difference.", "error")
        else:
            entry = JournalEntry(
                organization_id=current_user.organization_id,
                entry_date=entry_date, memo=memo, reference=reference,
                lines=lines, created_by=current_user.id, source="manual",
            )
            db.session.add(entry)
            db.session.flush()
            record_audit(
                "Accounting", "journal_posted",
                entity_type="JournalEntry", entity_id=entry.id,
                entity_label=reference or memo or f"Journal {entry_date.isoformat()}",
                details=f"Posted manual journal on {entry_date.isoformat()} ({len(lines)} lines, total {total_debit_base:,.2f}).",
            )
            db.session.commit()
            flash("Journal entry posted.", "success")
            checked_banks = set()
            for l in entry.lines:
                if (l.credit or 0) > 0 and l.account_id not in checked_banks:
                    checked_banks.add(l.account_id)
                    acct = Account.query.filter_by(id=l.account_id).first()
                    od_warn = bank_overdraft_warning(acct)
                    if od_warn:
                        flash(od_warn, "warning")
            return redirect(url_for("accounting.journal_list"))

    return render_template("accounting/journal_form.html", accounts=accounts, projects=all_projects,
                            funders=all_funders, today=date.today().isoformat())


@accounting_bp.route("/journal/<uuid:entry_id>/delete", methods=["POST"])
@login_required
@admin_required
def journal_delete(entry_id):
    entry = JournalEntry.query.filter_by(id=entry_id).first_or_404()
    if entry.source != "manual":
        flash("This entry was generated by another module — reverse it from there instead.", "error")
        return redirect(url_for("accounting.journal_list"))
    lock_err = current_user.organization.period_lock_error(entry.entry_date)
    if lock_err:
        flash(lock_err, "error")
        return redirect(url_for("accounting.journal_list"))
    # The attachments row cascade (delete-orphan) removes the DB records
    # automatically, but the files on disk are outside SQLAlchemy's
    # reach -- collect their names before the delete so we can clean
    # them up on disk too, once the transaction actually commits.
    stored_filenames = [a.stored_filename for a in entry.attachments]
    org_id = entry.organization_id
    deleted_label = entry.reference or entry.memo or f"Journal {entry.entry_date.isoformat()}"
    deleted_total = entry.total_debit_base
    deleted_date = entry.entry_date.isoformat()
    db.session.delete(entry)
    record_audit(
        "Accounting", "journal_deleted",
        entity_type="JournalEntry", entity_id=entry_id, entity_label=deleted_label,
        details=f"Deleted manual journal dated {deleted_date} (total {deleted_total:,.2f}).",
    )
    db.session.commit()
    for fn in stored_filenames:
        delete_attachment_file(current_app, org_id, fn)
    flash("Entry deleted.", "success")
    return redirect(url_for("accounting.journal_list"))


@accounting_bp.route("/journal/<uuid:entry_id>/attachments", methods=["POST"])
@login_required
def journal_attachment_upload(entry_id):
    entry = JournalEntry.query.filter_by(id=entry_id).first_or_404()
    f = request.files.get("attachment_file")
    try:
        stored_filename, original_filename, content_type, size = save_attachment(
            current_app, current_user.organization_id, f
        )
    except AttachmentError as e:
        flash(str(e), "error")
        return redirect(url_for("accounting.journal_list"))

    db.session.add(JournalAttachment(
        organization_id=current_user.organization_id,
        entry_id=entry.id, stored_filename=stored_filename, original_filename=original_filename,
        content_type=content_type, file_size=size, uploaded_by=current_user.id,
    ))
    db.session.commit()
    flash(f"Attached {original_filename}.", "success")
    return redirect(url_for("accounting.journal_list"))


@accounting_bp.route("/journal/<uuid:entry_id>/attachments/<uuid:attachment_id>")
@login_required
def journal_attachment_download(entry_id, attachment_id):
    # RLS already restricts this query to the current tenant; the
    # entry_id match additionally guards against an attachment id from
    # one entry being requested under a different entry's URL (a
    # belt-and-braces check, not a tenant-isolation one -- RLS already
    # makes the cross-tenant case impossible at the database level).
    att = JournalAttachment.query.filter_by(id=attachment_id, entry_id=entry_id).first_or_404()
    path = attachment_path(current_app, att.organization_id, att.stored_filename)
    if not os.path.exists(path):
        flash("That file is no longer available on the server.", "error")
        return redirect(url_for("accounting.journal_list"))
    return send_file(path, mimetype=att.content_type or "application/octet-stream",
                      as_attachment=True, download_name=att.original_filename)


@accounting_bp.route("/journal/<uuid:entry_id>/attachments/<uuid:attachment_id>/delete", methods=["POST"])
@login_required
def journal_attachment_delete(entry_id, attachment_id):
    att = JournalAttachment.query.filter_by(id=attachment_id, entry_id=entry_id).first_or_404()
    org_id, stored_filename, name = att.organization_id, att.stored_filename, att.original_filename
    db.session.delete(att)
    db.session.commit()
    delete_attachment_file(current_app, org_id, stored_filename)
    flash(f"Removed {name}.", "success")
    return redirect(url_for("accounting.journal_list"))


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------

def _account_totals_as_of(as_of):
    """Fetch all JournalLine rows up to as_of in ONE query and return
    {account_id: (debit, credit, debit_base, credit_base)} -- eliminates
    N+1 per-account queries on Trial Balance and Statement of Financial Position."""
    lines = _as_of_query(JournalLine.query, as_of).all()
    totals = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0])
    for l in lines:
        t = totals[l.account_id]
        t[0] += (l.debit or 0.0)
        t[1] += (l.credit or 0.0)
        t[2] += l.debit_base
        t[3] += l.credit_base
    return totals


def _trial_balance_rows(as_of):
    """Returns (rows, total_debit, total_credit) as of the given date.
    Each row is (account, bal_debit, bal_credit, bal_debit_base, bal_credit_base)."""
    accounts = Account.query.order_by(Account.code).all()
    totals_by_acct = _account_totals_as_of(as_of)
    rows = []
    total_debit = total_credit = 0.0
    for a in accounts:
        debit, credit, debit_base, credit_base = totals_by_acct.get(a.id, (0.0, 0.0, 0.0, 0.0))
        if debit == 0 and credit == 0:
            continue
        if a.normal_side == "debit":
            bal_debit, bal_credit = max(debit - credit, 0), max(credit - debit, 0)
            bal_debit_base, bal_credit_base = max(debit_base - credit_base, 0), max(credit_base - debit_base, 0)
        else:
            bal_credit, bal_debit = max(credit - debit, 0), max(debit - credit, 0)
            bal_credit_base, bal_debit_base = max(credit_base - debit_base, 0), max(debit_base - credit_base, 0)
        total_debit += bal_debit_base
        total_credit += bal_credit_base
        rows.append((a, bal_debit, bal_credit, bal_debit_base, bal_credit_base))
    return rows, total_debit, total_credit


def _parse_as_of():
    raw = request.args.get("as_of")
    if raw:
        try:
            return datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            pass
    return date.today()


@accounting_bp.route("/reports/trial-balance")
@login_required
def report_trial_balance():
    as_of = _parse_as_of()
    prior_as_of = _prior_year_date(as_of)
    rows, total_debit, total_credit = _trial_balance_rows(as_of)
    prior_rows, prior_total_debit, prior_total_credit = _trial_balance_rows(prior_as_of)
    prior_by_account = {a.id: (pbd, pbc) for a, _, _, pbd, pbc in prior_rows}
    rows_with_prior = [
        (a, bd_n, bc_n, bd, bc) + prior_by_account.get(a.id, (0.0, 0.0))
        for a, bd_n, bc_n, bd, bc in rows
    ]
    return render_template(
        "accounting/report_trial_balance.html", rows=rows_with_prior,
        total_debit=total_debit, total_credit=total_credit,
        as_of=as_of, prior_as_of=prior_as_of,
        prior_total_debit=prior_total_debit, prior_total_credit=prior_total_credit,
    )


def _parse_range():
    """Default range is Jan 1 of the current year through today -- the
    natural 'this fiscal year to date' window for an NGO whose fiscal
    year follows the calendar year."""
    today = date.today()
    start_raw = request.args.get("start")
    end_raw = request.args.get("end")
    try:
        start = datetime.strptime(start_raw, "%Y-%m-%d").date() if start_raw else date(today.year, 1, 1)
    except ValueError:
        start = date(today.year, 1, 1)
    try:
        end = datetime.strptime(end_raw, "%Y-%m-%d").date() if end_raw else today
    except ValueError:
        end = today
    return start, end


def _income_statement_totals(start, end, project_id=None):
    q = _range_query(JournalLine.query, start, end)
    if project_id:
        q = q.filter(JournalLine.project_id == project_id)
    lines = q.all()

    income_rows = defaultdict(float)
    expense_rows = defaultdict(float)
    for l in lines:
        if l.account.type == "Income":
            income_rows[l.account] += (l.credit_base - l.debit_base)
        elif l.account.type == "Expense":
            expense_rows[l.account] += (l.debit_base - l.credit_base)
    return income_rows, expense_rows


@accounting_bp.route("/reports/income-statement")
@login_required
def report_income_statement():
    project_id = _parse_uuid(request.args.get("project_id"))
    all_projects = Project.query.order_by(Project.name).all()
    start, end = _parse_range()
    prior_start, prior_end = _prior_year_date(start), _prior_year_date(end)

    income_rows, expense_rows = _income_statement_totals(start, end, project_id)
    prior_income_rows, prior_expense_rows = _income_statement_totals(prior_start, prior_end, project_id)

    total_income = sum(income_rows.values())
    total_expense = sum(expense_rows.values())
    prior_total_income = sum(prior_income_rows.values())
    prior_total_expense = sum(prior_expense_rows.values())

    selected_project = Project.query.filter_by(id=project_id).first() if project_id else None

    return render_template(
        "accounting/report_income_statement.html",
        income_rows=sorted(income_rows.items(), key=lambda x: x[0].code),
        expense_rows=sorted(expense_rows.items(), key=lambda x: x[0].code),
        prior_income_by_account={a.id: v for a, v in prior_income_rows.items()},
        prior_expense_by_account={a.id: v for a, v in prior_expense_rows.items()},
        total_income=total_income, total_expense=total_expense,
        net=total_income - total_expense,
        prior_total_income=prior_total_income, prior_total_expense=prior_total_expense,
        prior_net=prior_total_income - prior_total_expense,
        projects=all_projects, selected_project=selected_project,
        start=start, end=end, prior_start=prior_start, prior_end=prior_end,
    )


def _by_project_summaries(start, end, prior_start, prior_end):
    all_projects = Project.query.order_by(Project.name).all()
    summaries = []
    for p in all_projects:
        lines = _range_query(JournalLine.query.filter_by(project_id=p.id), start, end).all()
        prior_lines = _range_query(JournalLine.query.filter_by(project_id=p.id), prior_start, prior_end).all()
        income = sum(l.credit_base - l.debit_base for l in lines if l.account.type == "Income")
        expense = sum(l.debit_base - l.credit_base for l in lines if l.account.type == "Expense")
        prior_income = sum(l.credit_base - l.debit_base for l in prior_lines if l.account.type == "Income")
        prior_expense = sum(l.debit_base - l.credit_base for l in prior_lines if l.account.type == "Expense")
        reserved = p.reserved_funds
        summaries.append({
            "project": p, "funder": p.funder, "income": income, "expense": expense,
            "net": income - expense, "budget": p.budget or 0,
            "reserved": reserved,
            "remaining": (p.budget or 0) - expense,
            "available": (p.budget or 0) - expense - reserved,
            "prior_income": prior_income, "prior_expense": prior_expense,
            "prior_net": prior_income - prior_expense,
        })
    return summaries


@accounting_bp.route("/reports/by-project")
@login_required
def report_by_project():
    start, end = _parse_range()
    prior_start, prior_end = _prior_year_date(start), _prior_year_date(end)
    summaries = _by_project_summaries(start, end, prior_start, prior_end)
    return render_template("accounting/report_by_project.html", summaries=summaries,
                            start=start, end=end, prior_start=prior_start, prior_end=prior_end)


def _balance_sheet_data(as_of):
    accounts = Account.query.order_by(Account.code).all()
    totals_by_acct = _account_totals_as_of(as_of)
    balances_native = {}
    balances_base = {}
    for a in accounts:
        debit, credit, debit_base, credit_base = totals_by_acct.get(a.id, (0.0, 0.0, 0.0, 0.0))
        if a.normal_side == "debit":
            balances_native[a] = debit - credit
            balances_base[a] = debit_base - credit_base
        else:
            balances_native[a] = credit - debit
            balances_base[a] = credit_base - debit_base

    assets = [(a, balances_native[a], balances_base[a]) for a in accounts if a.type == "Asset" and balances_base[a] != 0]
    liabilities = [(a, balances_native[a], balances_base[a]) for a in accounts if a.type == "Liability" and balances_base[a] != 0]
    equity = [(a, balances_native[a], balances_base[a]) for a in accounts if a.type == "Equity" and balances_base[a] != 0]

    total_assets = sum((-b if a.contra else b) for a, _, b in assets)
    total_liabilities = sum(b for _, _, b in liabilities)
    total_equity_stated = sum(b for _, _, b in equity)

    total_income = sum(balances_base[a] for a in accounts if a.type == "Income")
    total_expense = sum(balances_base[a] for a in accounts if a.type == "Expense")
    net_surplus = total_income - total_expense
    total_equity = total_equity_stated + net_surplus

    return {
        "assets": assets, "liabilities": liabilities, "equity": equity,
        "total_assets": total_assets, "total_liabilities": total_liabilities,
        "total_equity": total_equity, "net_surplus": net_surplus,
        "balances_base_by_account": {a.id: b for a, b in balances_base.items()},
    }


@accounting_bp.route("/reports/balance-sheet")
@login_required
def report_balance_sheet():
    as_of = _parse_as_of()
    prior_as_of = _prior_year_date(as_of)
    data = _balance_sheet_data(as_of)
    prior_data = _balance_sheet_data(prior_as_of)

    return render_template(
        "accounting/report_balance_sheet.html",
        assets=data["assets"], liabilities=data["liabilities"], equity=data["equity"],
        total_assets=data["total_assets"], total_liabilities=data["total_liabilities"],
        total_equity=data["total_equity"], net_surplus=data["net_surplus"],
        prior_balances=prior_data["balances_base_by_account"],
        prior_total_assets=prior_data["total_assets"], prior_total_liabilities=prior_data["total_liabilities"],
        prior_total_equity=prior_data["total_equity"], prior_net_surplus=prior_data["net_surplus"],
        as_of=as_of, prior_as_of=prior_as_of,
    )


# ---------------------------------------------------------------------------
# Report exports (PDF / Excel) -- one download route per report, sharing
# the same period-parsing and data helpers as the on-screen version so
# the export always matches exactly what's on screen for that period.
# ---------------------------------------------------------------------------

def _export_response(fmt, filename_base, title, subtitle, headers, rows, totals_row=None, numeric_columns=None):
    org_name = current_user.organization.name if current_user.is_authenticated and current_user.organization else None
    if fmt == "pdf":
        orientation = request.args.get("orientation", "").strip().lower() or None
        buf = generate_report_pdf(title, subtitle, headers, rows, totals_row,
                                  org_name=org_name, orientation=orientation)
        return send_file(buf, mimetype="application/pdf", as_attachment=True,
                          download_name=f"{filename_base}.pdf")
    if fmt == "xlsx":
        buf = generate_report_excel(title, subtitle, headers, rows, totals_row, numeric_columns, org_name=org_name)
        return send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                          as_attachment=True, download_name=f"{filename_base}.xlsx")
    flash("Unknown export format.", "error")
    return redirect(url_for("accounting.dashboard"))


@accounting_bp.route("/reports/trial-balance/export/<fmt>")
@login_required
def report_trial_balance_export(fmt):
    as_of = _parse_as_of()
    prior_as_of = _prior_year_date(as_of)
    rows, total_debit, total_credit = _trial_balance_rows(as_of)
    prior_rows, prior_total_debit, prior_total_credit = _trial_balance_rows(prior_as_of)
    prior_by_account = {a.id: (pbd, pbc) for a, _, _, pbd, pbc in prior_rows}

    cur = current_user.organization.currency_code
    headers = ["Code", "Account", f"Debit ({cur})", f"Credit ({cur})",
               f"Prior Yr Debit ({prior_as_of.isoformat()})", f"Prior Yr Credit ({prior_as_of.isoformat()})"]
    out_rows = []
    for a, d, c, d_base, c_base in rows:
        pbd, pbc = prior_by_account.get(a.id, (0.0, 0.0))
        out_rows.append([a.code, a.name, round(d_base, 2), round(c_base, 2), round(pbd, 2), round(pbc, 2)])
    totals_row = ["", "Total", round(total_debit, 2), round(total_credit, 2),
                  round(prior_total_debit, 2), round(prior_total_credit, 2)]

    return _export_response(
        fmt, f"trial-balance-{as_of.isoformat()}", "Trial Balance",
        f"As of {as_of.strftime('%d %b %Y')} (comparative: {prior_as_of.strftime('%d %b %Y')})",
        headers, out_rows, totals_row, numeric_columns={2, 3, 4, 5},
    )


@accounting_bp.route("/reports/income-statement/export/<fmt>")
@login_required
def report_income_statement_export(fmt):
    project_id = _parse_uuid(request.args.get("project_id"))
    start, end = _parse_range()
    prior_start, prior_end = _prior_year_date(start), _prior_year_date(end)
    income_rows, expense_rows = _income_statement_totals(start, end, project_id)
    prior_income_rows, prior_expense_rows = _income_statement_totals(prior_start, prior_end, project_id)
    prior_income_by_account = {a.id: v for a, v in prior_income_rows.items()}
    prior_expense_by_account = {a.id: v for a, v in prior_expense_rows.items()}
    selected_project = Project.query.filter_by(id=project_id).first() if project_id else None

    cur = current_user.organization.currency_code
    headers = ["Code", "Account", f"Amount ({cur})", f"Prior Yr ({cur})"]
    out_rows = [["", "INCOME", "", ""]]
    for a, amt in sorted(income_rows.items(), key=lambda x: x[0].code):
        out_rows.append([a.code, a.name, round(amt, 2), round(prior_income_by_account.get(a.id, 0), 2)])
    out_rows.append(["", "Total Income", round(sum(income_rows.values()), 2), round(sum(prior_income_rows.values()), 2)])
    out_rows.append(["", "", "", ""])
    out_rows.append(["", "EXPENSES", "", ""])
    for a, amt in sorted(expense_rows.items(), key=lambda x: x[0].code):
        out_rows.append([a.code, a.name, round(amt, 2), round(prior_expense_by_account.get(a.id, 0), 2)])
    out_rows.append(["", "Total Expenses", round(sum(expense_rows.values()), 2), round(sum(prior_expense_rows.values()), 2)])

    net = sum(income_rows.values()) - sum(expense_rows.values())
    prior_net = sum(prior_income_rows.values()) - sum(prior_expense_rows.values())
    is_sme = current_user.organization.is_sme
    totals_row = ["", "Net Profit / (Loss)" if is_sme else "Net Surplus / (Deficit)", round(net, 2), round(prior_net, 2)]

    subtitle = f"{start.strftime('%d %b %Y')} to {end.strftime('%d %b %Y')}"
    if selected_project:
        subtitle += f" — {selected_project.name}"
    subtitle += f" (comparative: {prior_start.strftime('%d %b %Y')} to {prior_end.strftime('%d %b %Y')})"

    return _export_response(
        fmt, f"{'profit-and-loss' if is_sme else 'income-statement'}-{start.isoformat()}-to-{end.isoformat()}",
        "Profit & Loss Statement" if is_sme else "Income Statement",
        subtitle, headers, out_rows, totals_row, numeric_columns={2, 3},
    )


@accounting_bp.route("/reports/by-project/export/<fmt>")
@login_required
def report_by_project_export(fmt):
    start, end = _parse_range()
    prior_start, prior_end = _prior_year_date(start), _prior_year_date(end)
    summaries = _by_project_summaries(start, end, prior_start, prior_end)

    cur = current_user.organization.currency_code
    is_sme = current_user.organization.is_sme
    if is_sme:
        headers = ["Job / Cost Centre", f"Revenue ({cur})", f"Expense ({cur})", f"Net Profit ({cur})",
                   f"Budget ({cur})", f"Remaining ({cur})", "Prior Yr Revenue", "Prior Yr Expense", "Prior Yr Net"]
        out_rows = [
            [
                s["project"].name,
                round(s["income"], 2), round(s["expense"], 2), round(s["net"], 2),
                round(s["budget"], 2) if s["budget"] else "", round(s["remaining"], 2) if s["budget"] else "",
                round(s["prior_income"], 2), round(s["prior_expense"], 2), round(s["prior_net"], 2),
            ]
            for s in summaries
        ]
        num_cols = {1, 2, 3, 4, 5, 6, 7, 8}
        title = "Profit & Loss by Job / Cost Centre"
        fname = f"by-job-{start.isoformat()}-to-{end.isoformat()}"
    else:
        headers = ["Project", "Funder", f"Income ({cur})", f"Expense ({cur})", f"Net ({cur})",
                   f"Budget ({cur})", f"Remaining ({cur})", "Prior Yr Income", "Prior Yr Expense", "Prior Yr Net"]
        out_rows = [
            [
                s["project"].name, s["funder"].name if s["funder"] else "",
                round(s["income"], 2), round(s["expense"], 2), round(s["net"], 2),
                round(s["budget"], 2) if s["budget"] else "", round(s["remaining"], 2) if s["budget"] else "",
                round(s["prior_income"], 2), round(s["prior_expense"], 2), round(s["prior_net"], 2),
            ]
            for s in summaries
        ]
        num_cols = {2, 3, 4, 5, 6, 7, 8, 9}
        title = "Income & Expense by Project / Funder"
        fname = f"by-project-{start.isoformat()}-to-{end.isoformat()}"

    subtitle = f"{start.strftime('%d %b %Y')} to {end.strftime('%d %b %Y')} (comparative: {prior_start.strftime('%d %b %Y')} to {prior_end.strftime('%d %b %Y')})"
    return _export_response(
        fmt, fname, title, subtitle, headers, out_rows, numeric_columns=num_cols,
    )


@accounting_bp.route("/reports/balance-sheet/export/<fmt>")
@login_required
def report_balance_sheet_export(fmt):
    as_of = _parse_as_of()
    prior_as_of = _prior_year_date(as_of)
    data = _balance_sheet_data(as_of)
    prior_data = _balance_sheet_data(prior_as_of)
    prior_balances = prior_data["balances_base_by_account"]

    cur = current_user.organization.currency_code
    headers = ["Code", "Account", f"Amount ({cur})", f"Prior Yr ({prior_as_of.isoformat()})"]
    out_rows = [["", "ASSETS", "", ""]]
    for a, native, base in data["assets"]:
        val = -base if a.contra else base
        prior_val = (-1 if a.contra else 1) * prior_balances.get(a.id, 0)
        out_rows.append([a.code, a.name, round(val, 2), round(prior_val, 2)])
    out_rows.append(["", "Total Assets", round(data["total_assets"], 2), round(prior_data["total_assets"], 2)])
    out_rows.append(["", "", "", ""])
    out_rows.append(["", "LIABILITIES", "", ""])
    for a, native, base in data["liabilities"]:
        out_rows.append([a.code, a.name, round(base, 2), round(prior_balances.get(a.id, 0), 2)])
    out_rows.append(["", "Total Liabilities", round(data["total_liabilities"], 2), round(prior_data["total_liabilities"], 2)])
    out_rows.append(["", "", "", ""])
    is_sme = current_user.organization.is_sme
    out_rows.append(["", "OWNER'S EQUITY & RETAINED EARNINGS" if is_sme else "EQUITY / NET ASSETS", "", ""])
    for a, native, base in data["equity"]:
        out_rows.append([a.code, a.name, round(base, 2), round(prior_balances.get(a.id, 0), 2)])
    out_rows.append(["", "Current Year Net Profit / (Loss)" if is_sme else "Current Year Surplus/(Deficit)", round(data["net_surplus"], 2), round(prior_data["net_surplus"], 2)])
    totals_row = ["", "Total Liabilities + Equity",
                  round(data["total_liabilities"] + data["total_equity"], 2),
                  round(prior_data["total_liabilities"] + prior_data["total_equity"], 2)]

    subtitle = f"As of {as_of.strftime('%d %b %Y')} (comparative: {prior_as_of.strftime('%d %b %Y')})"
    return _export_response(
        fmt, f"statement-of-financial-position-{as_of.isoformat()}", "Statement of Financial Position",
        subtitle, headers, out_rows, totals_row, numeric_columns={2, 3},
    )


# ---------------------------------------------------------------------------
# VAT Return Summary (UK HMRC 9-Box MTD & Nigeria FIRS Monthly VAT Schedule)
# ---------------------------------------------------------------------------

def _vat_return_data(start, end):
    from app.models.invoicing import Invoice, CreditNote
    from app.models.purchasing import Bill

    invs = (
        Invoice.query
        .filter(Invoice.status.in_(["sent", "partial", "paid"]),
                Invoice.issue_date >= start, Invoice.issue_date <= end)
        .order_by(Invoice.issue_date.asc(), Invoice.invoice_number.asc())
        .all()
    )
    cns = (
        CreditNote.query
        .filter(CreditNote.issue_date >= start, CreditNote.issue_date <= end)
        .order_by(CreditNote.issue_date.asc(), CreditNote.credit_note_number.asc())
        .all()
    )
    bills = (
        Bill.query
        .filter(Bill.status.in_(["open", "partial", "paid"]),
                Bill.bill_date >= start, Bill.bill_date <= end)
        .order_by(Bill.bill_date.asc(), Bill.bill_number.asc())
        .all()
    )

    schedule = []
    sales_net = 0.0
    output_vat = 0.0
    for inv in invs:
        sub = inv.subtotal
        vat = inv.vat_amount
        sales_net += sub
        output_vat += vat
        schedule.append({
            "date": inv.issue_date,
            "ref": inv.invoice_number,
            "kind": "Sales Invoice",
            "party": inv.customer.name,
            "net": round(sub, 2),
            "vat_rate": inv.vat_rate or 0.0,
            "output_vat": round(vat, 2),
            "input_vat": 0.0,
        })

    for cn in cns:
        sales_net -= (cn.subtotal or 0.0)
        output_vat -= (cn.vat_amount or 0.0)
        schedule.append({
            "date": cn.issue_date,
            "ref": cn.credit_note_number,
            "kind": "Credit Note",
            "party": cn.customer.name,
            "net": round(-(cn.subtotal or 0.0), 2),
            "vat_rate": cn.vat_rate or 0.0,
            "output_vat": round(-(cn.vat_amount or 0.0), 2),
            "input_vat": 0.0,
        })

    # Inspect direct journal entries on 2230 (VAT Payable / VAT Control) outside invoice/credit_note
    input_vat = 0.0
    vat_acct = Account.query.filter_by(code="2230").first()
    if vat_acct:
        vat_jlines = (
            _range_query(JournalLine.query.filter(JournalLine.account_id == vat_acct.id), start, end)
            .order_by(JournalEntry.entry_date.asc())
            .all()
        )
        for jl in vat_jlines:
            src = (jl.entry.source or "").lower()
            if src in ("invoice", "credit_note"):
                continue
            memo_l = (jl.entry.memo or "").lower()
            # Skip VAT remittance payments to tax authority when calculating input VAT
            if any(w in memo_l for w in ("remittance", "vat payment", "hmrc vat", "firs vat")):
                continue
            cr = round(jl.credit_base, 2)
            dr = round(jl.debit_base, 2)
            if cr > 0:
                output_vat += cr
            if dr > 0:
                input_vat += dr
            if cr > 0 or dr > 0:
                schedule.append({
                    "date": jl.entry.entry_date,
                    "ref": jl.entry.reference or f"JE-{str(jl.entry.id)[:6].upper()}",
                    "kind": "Journal VAT",
                    "party": jl.description or jl.entry.memo or "VAT Adjustment",
                    "net": 0.0,
                    "vat_rate": 0.0,
                    "output_vat": cr,
                    "input_vat": dr,
                })

    # Purchases ex-VAT (approved vendor bills + direct operating expense entries)
    purchases_net = sum(b.total for b in bills)
    direct_exp_lines = (
        _range_query(JournalLine.query, start, end)
        .join(Account, JournalLine.account_id == Account.id)
        .filter(Account.type == "Expense", JournalEntry.source.in_(["manual", "project_expense", "expense"]))
        .all()
    )
    purchases_net += sum(l.debit_base - l.credit_base for l in direct_exp_lines)

    schedule.sort(key=lambda r: (r["date"], r["ref"]))

    box1 = round(output_vat, 2)
    box2 = 0.0
    box3 = round(box1 + box2, 2)
    box4 = round(input_vat, 2)
    box5 = round(box3 - box4, 2)
    box6 = round(sales_net, 2)
    box7 = round(purchases_net, 2)
    box8 = 0.0
    box9 = 0.0

    return {
        "box1": box1, "box2": box2, "box3": box3, "box4": box4,
        "box5": box5, "box6": box6, "box7": box7, "box8": box8, "box9": box9,
        "output_vat": box1,
        "input_vat": box4,
        "net_vat": box5,
        "sales_net": box6,
        "purchases_net": box7,
        "schedule": schedule,
    }


@accounting_bp.route("/reports/vat-return")
@login_required
def report_vat_return():
    start, end = _parse_range()
    data = _vat_return_data(start, end)
    return render_template("accounting/report_vat_return.html", data=data, start=start, end=end)


@accounting_bp.route("/reports/vat-return/export/<fmt>")
@login_required
def report_vat_return_export(fmt):
    org = current_user.organization
    cur = org.currency_code
    start, end = _parse_range()
    data = _vat_return_data(start, end)
    subtitle = f"VAT Period: {start.strftime('%d %b %Y')} to {end.strftime('%d %b %Y')}"

    if org.is_uk:
        title = "UK HMRC VAT Return Summary (9-Box MTD)"
        headers = ["Box", "HMRC VAT Return Description", f"Amount ({cur})"]
        rows = [
            ["Box 1", "VAT due in this period on sales and other outputs", round(data["box1"], 2)],
            ["Box 2", "VAT due on acquisitions of goods from EU Member States", round(data["box2"], 2)],
            ["Box 3", "Total VAT due (sum of Boxes 1 and 2)", round(data["box3"], 2)],
            ["Box 4", "VAT reclaimed in this period on purchases and other inputs", round(data["box4"], 2)],
            ["Box 5", "Net VAT to pay to HMRC (or reclaim if negative)", round(data["box5"], 2)],
            ["Box 6", "Total value of sales and all other outputs excluding VAT", round(data["box6"], 2)],
            ["Box 7", "Total value of purchases and all other inputs excluding VAT", round(data["box7"], 2)],
            ["Box 8", "Total value of supplies of goods to EU Member States (ex VAT)", round(data["box8"], 2)],
            ["Box 9", "Total value of acquisitions of goods from EU Member States (ex VAT)", round(data["box9"], 2)],
        ]
        totals_row = ["Box 5", "Net VAT Payable / (Reclaimable)", round(data["box5"], 2)]
        return _export_response(
            fmt, f"uk-vat-return-{start.isoformat()}-to-{end.isoformat()}",
            title, subtitle, headers, rows, totals_row, numeric_columns={2},
        )
    else:
        title = "Nigeria FIRS VAT Schedule"
        headers = ["Date", "Reference", "Type", "Counterparty / Description", f"Net Value ({cur})", f"Output VAT ({cur})", f"Input VAT ({cur})"]
        rows = [
            [r["date"].isoformat(), r["ref"], r["kind"], r["party"], r["net"], r["output_vat"], r["input_vat"]]
            for r in data["schedule"]
        ]
        totals_row = ["", "", "", "Net VAT Payable to FIRS", data["sales_net"], data["output_vat"], data["input_vat"]]
        return _export_response(
            fmt, f"firs-vat-schedule-{start.isoformat()}-to-{end.isoformat()}",
            title, subtitle, headers, rows, totals_row, numeric_columns={4, 5, 6},
        )


# ---------------------------------------------------------------------------
# Statement of Cash Flows (IAS 7 Direct Method)
# ---------------------------------------------------------------------------

def _cash_flow_data(start, end):
    cash_accounts = Account.query.filter_by(is_cash_or_bank=True).order_by(Account.code).all()
    cash_ids = {a.id for a in cash_accounts}

    # Opening cash as of day before start
    prior_day = start - timedelta(days=1)
    open_totals = _account_totals_as_of(prior_day)
    opening_cash = round(sum(open_totals[aid][2] - open_totals[aid][3] for aid in cash_ids if aid in open_totals), 2)

    close_totals = _account_totals_as_of(end)
    closing_cash = round(sum(close_totals[aid][2] - close_totals[aid][3] for aid in cash_ids if aid in close_totals), 2)

    # Fetch all JournalEntries in [start, end] that have at least one cash/bank line
    entries = (
        JournalEntry.query
        .filter(JournalEntry.entry_date >= start, JournalEntry.entry_date <= end)
        .order_by(JournalEntry.entry_date.asc())
        .all()
    )

    operating = defaultdict(float)
    investing = defaultdict(float)
    financing = defaultdict(float)

    for entry in entries:
        net_cash = 0.0
        counterparts = []
        for l in entry.lines:
            if l.account_id in cash_ids:
                net_cash += (l.debit_base - l.credit_base)
            else:
                counterparts.append(l)
        net_cash = round(net_cash, 2)
        if abs(net_cash) < 0.005:
            # Non-cash journal entry OR bank-to-bank internal transfer
            continue

        src = (entry.source or "").lower()
        # Pick primary non-cash counterpart (largest absolute base amount)
        primary = max(counterparts, key=lambda l: abs(l.debit_base - l.credit_base)) if counterparts else None
        p_acct = primary.account if primary else None

        if src == "asset_purchase" or (p_acct and p_acct.type == "Asset" and "1500" <= p_acct.code < "2000"):
            label = f"{p_acct.code} {p_acct.name}" if p_acct else "Fixed Asset Additions / Disposals"
            investing[label] = round(investing[label] + net_cash, 2)
        elif p_acct and (p_acct.type == "Equity" or (p_acct.type == "Liability" and p_acct.code >= "2500")):
            label = f"{p_acct.code} {p_acct.name}"
            financing[label] = round(financing[label] + net_cash, 2)
        else:
            if src == "invoice_payment" or (p_acct and p_acct.code == "2300"):
                label = "Cash received from customers (Invoices)"
            elif src == "bill_payment" or (p_acct and p_acct.code == "2000"):
                label = "Cash paid to suppliers (Vendor Bills)"
            elif src == "payroll":
                label = "Cash paid to employees & payroll taxes"
            elif p_acct:
                label = f"{p_acct.code} {p_acct.name}"
            else:
                label = "Other operating cash flows"
            operating[label] = round(operating[label] + net_cash, 2)

    op_rows = sorted(((k, v) for k, v in operating.items() if abs(v) >= 0.005), key=lambda x: -x[1])
    inv_rows = sorted(((k, v) for k, v in investing.items() if abs(v) >= 0.005), key=lambda x: -x[1])
    fin_rows = sorted(((k, v) for k, v in financing.items() if abs(v) >= 0.005), key=lambda x: -x[1])

    net_operating = round(sum(v for _, v in op_rows), 2)
    net_investing = round(sum(v for _, v in inv_rows), 2)
    net_financing = round(sum(v for _, v in fin_rows), 2)
    net_change = round(net_operating + net_investing + net_financing, 2)

    return {
        "operating_rows": op_rows,
        "investing_rows": inv_rows,
        "financing_rows": fin_rows,
        "net_operating": net_operating,
        "net_investing": net_investing,
        "net_financing": net_financing,
        "net_change": net_change,
        "opening_cash": opening_cash,
        "closing_cash": closing_cash,
        "reconciled": abs(round(opening_cash + net_change, 2) - closing_cash) <= 0.02,
    }


@accounting_bp.route("/reports/cash-flow")
@login_required
def report_cash_flow():
    start, end = _parse_range()
    data = _cash_flow_data(start, end)
    return render_template("accounting/report_cash_flow.html", data=data, start=start, end=end)


@accounting_bp.route("/reports/cash-flow/export/<fmt>")
@login_required
def report_cash_flow_export(fmt):
    cur = current_user.organization.currency_code
    start, end = _parse_range()
    data = _cash_flow_data(start, end)
    headers = ["Category / Line Item", f"Amount ({cur})"]
    rows = [["OPERATING ACTIVITIES", ""]]
    for lbl, val in data["operating_rows"]:
        rows.append([f"  {lbl}", round(val, 2)])
    rows.append(["Net Cash from Operating Activities", data["net_operating"]])
    rows.append(["", ""])
    rows.append(["INVESTING ACTIVITIES", ""])
    for lbl, val in data["investing_rows"]:
        rows.append([f"  {lbl}", round(val, 2)])
    rows.append(["Net Cash from Investing Activities", data["net_investing"]])
    rows.append(["", ""])
    rows.append(["FINANCING ACTIVITIES", ""])
    for lbl, val in data["financing_rows"]:
        rows.append([f"  {lbl}", round(val, 2)])
    rows.append(["Net Cash from Financing Activities", data["net_financing"]])
    rows.append(["", ""])
    rows.append(["Net Increase / (Decrease) in Cash", data["net_change"]])
    rows.append([f"Opening Cash Balance (as of {(start - timedelta(days=1)).strftime('%d %b %Y')})", data["opening_cash"]])
    totals_row = [f"Closing Cash Balance (as of {end.strftime('%d %b %Y')})", data["closing_cash"]]

    subtitle = f"Direct Method — {start.strftime('%d %b %Y')} to {end.strftime('%d %b %Y')}"
    return _export_response(
        fmt, f"statement-of-cash-flows-{start.isoformat()}-to-{end.isoformat()}",
        "Statement of Cash Flows", subtitle, headers, rows, totals_row, numeric_columns={1},
    )
