"""Financial & Narrative Report Studio — Ledger Aggregation & AI Drafting Service.

Key design guarantees:
  1. Every financial figure is computed deterministically in Python/SQL directly
     from Acquiral's General Ledger (never computed or invented by an LLM).
  2. AI narrative drafting (Gemini, with built-in structured fallback) receives
     ONLY aggregated period/project totals and the user's qualitative notes —
     never employee PII, donor contact emails, or bank account numbers.
  3. Terminology adapts automatically to NGO / Charity vs SME / Business mode
     and Nigeria (NGN) vs United Kingdom (GBP) jurisdiction.
"""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func

from app.extensions import db
from app.models.accounting import Account, Funder, JournalEntry, JournalLine, Project

log = logging.getLogger("acquiral.narrative")

LLM_TIMEOUT_SECONDS = 25

REPORT_TYPES_NGO = [
    {
        "key": "donor_grant",
        "label": "Donor Grant Financial & Narrative Report",
        "short": "Donor Grant Report",
        "description": "Institutional donor reporting combining grant narrative, beneficiary outcomes, budget vs. actual utilisation, and fund statements.",
        "default_audience": "Grantmaking Partner / Institutional Donor",
        "icon": "bi-award",
    },
    {
        "key": "quarterly_programme",
        "label": "Quarterly Programme & Finance Report",
        "short": "Quarterly Programme Report",
        "description": "Quarterly leadership & committee report uniting project delivery milestones, burn-rate variances, and cash flow.",
        "default_audience": "Senior Leadership & Finance Committee",
        "icon": "bi-calendar3-range",
    },
    {
        "key": "annual_trustees",
        "label": "Annual Trustees' & Financial Report",
        "short": "Annual Trustees' Report",
        "description": "Comprehensive annual trustees' narrative paired with Statement of Financial Activities, Balance Sheet, and Governance review.",
        "default_audience": "Board of Trustees & Regulators",
        "icon": "bi-bank2",
    },
]

REPORT_TYPES_SME = [
    {
        "key": "management_pack",
        "label": "Monthly / Quarterly Management Pack",
        "short": "Management Pack",
        "description": "Executive management report combining Profit & Loss variance commentary, job/cost-centre margins, and cash flow outlook.",
        "default_audience": "Executive Management Team",
        "icon": "bi-briefcase",
    },
    {
        "key": "board_investor",
        "label": "Board & Investor Performance Report",
        "short": "Board & Investor Report",
        "description": "Boardroom-ready performance narrative paired with comparative P&L, Balance Sheet, Cash Flow, and strategic KPIs.",
        "default_audience": "Board of Directors & Shareholders",
        "icon": "bi-graph-up-arrow",
    },
    {
        "key": "lender_pack",
        "label": "Bank & Lender Financial Pack",
        "short": "Bank / Lender Pack",
        "description": "Structured credit & working-capital narrative supported by audited ledger statements, liquidity position, and outlook.",
        "default_audience": "Banking Partner / Credit Committee",
        "icon": "bi-building-check",
    },
]

ALL_REPORT_TYPES = {r["key"]: r for r in (REPORT_TYPES_NGO + REPORT_TYPES_SME)}


def report_types_for_org(org) -> list[dict[str, str]]:
    return REPORT_TYPES_SME if (org and org.is_sme) else REPORT_TYPES_NGO


def report_type_meta(report_type: str, org=None) -> dict[str, str]:
    if report_type in ALL_REPORT_TYPES:
        return ALL_REPORT_TYPES[report_type]
    defaults = report_types_for_org(org)
    return defaults[0]


def section_schema(is_sme: bool) -> list[dict[str, str]]:
    """Ordered narrative sections tailored to NGO vs SME terminology."""
    if is_sme:
        return [
            {
                "key": "executive_summary",
                "title": "1. Executive Summary",
                "hint": "High-level summary of commercial performance, revenue trajectory, profitability, and liquidity for the period.",
                "placeholder": "Summarise headline revenue, net profit margin, key commercial wins, and overall financial health...",
            },
            {
                "key": "activities_achievements",
                "title": "2. Operational Highlights & Key Deliverables",
                "hint": "Major client deliveries, product/service milestones, team updates, and operational progress achieved during the period.",
                "placeholder": "Describe major sales wins, completed client jobs/projects, operational improvements, and KPIs achieved...",
            },
            {
                "key": "financial_commentary",
                "title": "3. Financial Performance & Variance Commentary",
                "hint": "Explain key revenue drivers, major cost movements, budget vs. actual variances, and cash flow / working-capital dynamics.",
                "placeholder": "Explain revenue changes vs. prior year, major expense categories, job/cost-centre margins, and cash position...",
            },
            {
                "key": "challenges_risks",
                "title": "4. Challenges, Risks & Mitigations",
                "hint": "Key operational, market, FX, supply-chain, or receivables risks encountered and the mitigation actions underway.",
                "placeholder": "Outline key risks (e.g., supplier pricing, receivables aging, FX exposure) and concrete mitigations...",
            },
            {
                "key": "governance_compliance",
                "title": "5. Governance, Tax Compliance & Internal Controls",
                "hint": "Confirm VAT filing status, statutory payroll compliance, period-lock status, and internal approval controls.",
                "placeholder": "Note VAT/HMRC/FIRS compliance, statutory payroll filings, accounting period locks, and audit readiness...",
            },
            {
                "key": "outlook_next_steps",
                "title": "6. Strategic Outlook & Next Period Priorities",
                "hint": "Top commercial priorities, pipeline expectations, hiring/capex plans, and targets for the next period.",
                "placeholder": "Detail key priorities, sales pipeline focus, planned investments, and financial targets for next period...",
            },
        ]
    return [
        {
            "key": "executive_summary",
            "title": "1. Executive Summary",
            "hint": "Concise overview of grant implementation, programme impact, funding utilisation, and financial stewardship.",
            "placeholder": "Summarise overall mission progress, donor grant performance, headline income/expenditure, and key takeaways...",
        },
        {
            "key": "activities_achievements",
            "title": "2. Programme Activities, Milestones & Impact",
            "hint": "Activities delivered, beneficiaries reached, community outcomes, and milestones achieved against grant objectives.",
            "placeholder": "Describe key field activities completed, beneficiary reach, deliverables met, and community impact...",
        },
        {
            "key": "financial_commentary",
            "title": "3. Financial Performance & Budget Variance Analysis",
            "hint": "Explain grant receipts, burn rate, significant budget-vs-actual variances, restricted fund balances, and cash stewardship.",
            "placeholder": "Explain budget utilisation %, reasons for over/under-spend, restricted vs. unrestricted balances, and cash flow...",
        },
        {
            "key": "challenges_risks",
            "title": "4. Implementation Challenges, Risks & Mitigations",
            "hint": "Operational, procurement, safeguarding, FX, or external context challenges and how the team mitigated them.",
            "placeholder": "Document field/procurement delays, FX impacts, compliance risks, and corrective measures taken...",
        },
        {
            "key": "governance_compliance",
            "title": "5. Governance, Donor Compliance & Audit Readiness",
            "hint": "Confirm restricted-fund ring-fencing, maker-checker PO approvals, statutory payroll compliance, and audit trail integrity.",
            "placeholder": "Note restricted-grant controls, PO approval workflows, period locks, safeguarding, and external audit status...",
        },
        {
            "key": "outlook_next_steps",
            "title": "6. Next Period Workplan & Priorities",
            "hint": "Upcoming programme milestones, planned disbursements, grant renewal pipeline, and key focus areas.",
            "placeholder": "Outline next quarter's field activities, expected grant drawdowns, and upcoming donor reporting milestones...",
        },
    ]


def default_kpi_placeholders(is_sme: bool) -> list[dict[str, str]]:
    if is_sme:
        return [
            {"label": "Active Clients / Customers Served", "target": "", "actual": "", "notes": ""},
            {"label": "On-Time Project / Order Delivery (%)", "target": "", "actual": "", "notes": ""},
            {"label": "Average Debtor Collection Days", "target": "", "actual": "", "notes": ""},
        ]
    return [
        {"label": "Direct Beneficiaries Reached", "target": "", "actual": "", "notes": ""},
        {"label": "Planned Programme Activities Completed (%)", "target": "", "actual": "", "notes": ""},
        {"label": "Communities / Sites Covered", "target": "", "actual": "", "notes": ""},
    ]


def _prior_year_date(d: date) -> date:
    try:
        return d.replace(year=d.year - 1)
    except ValueError:
        return d.replace(year=d.year - 1, day=28)


def _pct_change(current: float, prior: float) -> float | None:
    if abs(prior) < 0.005:
        return None
    return round(((current - prior) / abs(prior)) * 100.0, 1)


def _fmt_money(amount: float, sym: str) -> str:
    if amount < 0:
        return f"-{sym}{abs(amount):,.2f}"
    return f"{sym}{amount:,.2f}"


def gather_financial_snapshot(
    org,
    period_start: date,
    period_end: date,
    project_id=None,
    funder_id=None,
) -> dict[str, Any]:
    """Deterministically gather verified ledger financials for the report period.

    Runs inside the active tenant RLS context for `org`. Every number comes
    straight from posted JournalEntries / JournalLines / Projects / Funders.
    """
    prior_start = _prior_year_date(period_start)
    prior_end = _prior_year_date(period_end)

    cur_code = org.currency_code if org else "NGN"
    cur_sym = org.currency_symbol if org else "₦"

    # Determine optional project filter scope
    selected_project = Project.query.filter_by(id=project_id).first() if project_id else None
    selected_funder = Funder.query.filter_by(id=funder_id).first() if funder_id else None

    scoped_project_ids: list | None = None
    if selected_project:
        scoped_project_ids = [selected_project.id]
    elif selected_funder:
        scoped_project_ids = [p.id for p in Project.query.filter_by(funder_id=selected_funder.id).all()]

    def _income_expense_for_range(s: date, e: date):
        q = (
            JournalLine.query.join(JournalEntry)
            .filter(JournalEntry.entry_date >= s, JournalEntry.entry_date <= e)
        )
        if selected_project:
            q = q.filter(JournalLine.project_id == selected_project.id)
        elif selected_funder:
            if scoped_project_ids:
                q = q.filter(
                    db.or_(
                        JournalLine.funder_id == selected_funder.id,
                        JournalLine.project_id.in_(scoped_project_ids),
                    )
                )
            else:
                q = q.filter(JournalLine.funder_id == selected_funder.id)

        inc = defaultdict(float)
        exp = defaultdict(float)
        for line in q.all():
            if not line.account:
                continue
            if line.account.type == "Income":
                inc[line.account] += float(line.credit_base or 0.0) - float(line.debit_base or 0.0)
            elif line.account.type == "Expense":
                exp[line.account] += float(line.debit_base or 0.0) - float(line.credit_base or 0.0)
        return inc, exp

    inc_cur, exp_cur = _income_expense_for_range(period_start, period_end)
    inc_pri, exp_pri = _income_expense_for_range(prior_start, prior_end)

    all_inc_accts = sorted(set(inc_cur.keys()) | set(inc_pri.keys()), key=lambda a: a.code)
    all_exp_accts = sorted(set(exp_cur.keys()) | set(exp_pri.keys()), key=lambda a: a.code)

    income_rows = []
    for a in all_inc_accts:
        cv = round(inc_cur.get(a, 0.0), 2)
        pv = round(inc_pri.get(a, 0.0), 2)
        if abs(cv) < 0.005 and abs(pv) < 0.005:
            continue
        income_rows.append({
            "code": a.code,
            "name": a.name,
            "current": cv,
            "prior": pv,
            "variance": round(cv - pv, 2),
            "variance_pct": _pct_change(cv, pv),
        })

    expense_rows = []
    for a in all_exp_accts:
        cv = round(exp_cur.get(a, 0.0), 2)
        pv = round(exp_pri.get(a, 0.0), 2)
        if abs(cv) < 0.005 and abs(pv) < 0.005:
            continue
        expense_rows.append({
            "code": a.code,
            "name": a.name,
            "current": cv,
            "prior": pv,
            "variance": round(cv - pv, 2),
            "variance_pct": _pct_change(cv, pv),
        })

    total_income = round(sum(r["current"] for r in income_rows), 2)
    total_expense = round(sum(r["current"] for r in expense_rows), 2)
    net_result = round(total_income - total_expense, 2)

    prior_total_income = round(sum(r["prior"] for r in income_rows), 2)
    prior_total_expense = round(sum(r["prior"] for r in expense_rows), 2)
    prior_net_result = round(prior_total_income - prior_total_expense, 2)

    # ---- Balance Sheet as of period_end (organisation-wide) ----
    accounts = Account.query.order_by(Account.code).all()
    rate_expr = func.coalesce(JournalLine.exchange_rate, 1.0)
    bs_rows = (
        db.session.query(
            JournalLine.account_id,
            func.coalesce(func.sum(func.coalesce(JournalLine.debit, 0.0) * rate_expr), 0.0),
            func.coalesce(func.sum(func.coalesce(JournalLine.credit, 0.0) * rate_expr), 0.0),
        )
        .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
        .filter(JournalEntry.entry_date <= period_end)
        .group_by(JournalLine.account_id)
        .all()
    )
    totals_by_acct = {aid: (float(db_b), float(cr_b)) for aid, db_b, cr_b in bs_rows}

    bs_assets, bs_liabilities, bs_equity = [], [], []
    bs_income_cum, bs_expense_cum = 0.0, 0.0
    for a in accounts:
        db_b, cr_b = totals_by_acct.get(a.id, (0.0, 0.0))
        bal = round((db_b - cr_b) if a.normal_side == "debit" else (cr_b - db_b), 2)
        if a.type == "Asset" and abs(bal) >= 0.005:
            signed_val = -bal if a.contra else bal
            bs_assets.append({"code": a.code, "name": a.name, "amount": signed_val, "contra": bool(a.contra)})
        elif a.type == "Liability" and abs(bal) >= 0.005:
            bs_liabilities.append({"code": a.code, "name": a.name, "amount": bal})
        elif a.type == "Equity" and abs(bal) >= 0.005:
            bs_equity.append({"code": a.code, "name": a.name, "amount": bal})
        elif a.type == "Income":
            bs_income_cum += bal
        elif a.type == "Expense":
            bs_expense_cum += bal

    total_assets = round(sum(r["amount"] for r in bs_assets), 2)
    total_liabilities = round(sum(r["amount"] for r in bs_liabilities), 2)
    retained_surplus = round(bs_income_cum - bs_expense_cum, 2)
    total_equity = round(sum(r["amount"] for r in bs_equity) + retained_surplus, 2)

    # ---- Cash Flow (Direct Method) for period_start..period_end ----
    cash_accounts = [a for a in accounts if a.type == "Asset" and a.is_cash_or_bank]
    cash_ids = {a.id for a in cash_accounts}

    def _cash_balance_as_of(d: date) -> float:
        if not cash_ids:
            return 0.0
        row = (
            db.session.query(
                func.coalesce(func.sum(func.coalesce(JournalLine.debit, 0.0) * rate_expr), 0.0),
                func.coalesce(func.sum(func.coalesce(JournalLine.credit, 0.0) * rate_expr), 0.0),
            )
            .join(JournalEntry, JournalLine.entry_id == JournalEntry.id)
            .filter(JournalLine.account_id.in_(cash_ids), JournalEntry.entry_date <= d)
            .first()
        )
        return round(float(row[0] or 0.0) - float(row[1] or 0.0), 2) if row else 0.0

    opening_cash = _cash_balance_as_of(period_start - timedelta(days=1))
    closing_cash = _cash_balance_as_of(period_end)

    operating = defaultdict(float)
    investing = defaultdict(float)
    financing = defaultdict(float)

    if cash_ids:
        cash_entries = (
            JournalEntry.query.filter(JournalEntry.entry_date >= period_start, JournalEntry.entry_date <= period_end)
            .join(JournalLine)
            .filter(JournalLine.account_id.in_(cash_ids))
            .distinct()
            .all()
        )
        for entry in cash_entries:
            net_cash = 0.0
            counterparts = []
            for l in entry.lines:
                if l.account_id in cash_ids:
                    net_cash += float(l.debit_base or 0.0) - float(l.credit_base or 0.0)
                else:
                    counterparts.append(l)
            net_cash = round(net_cash, 2)
            if abs(net_cash) < 0.005:
                continue
            src = (entry.source or "").lower()
            primary = max(counterparts, key=lambda l: abs(float(l.debit_base or 0.0) - float(l.credit_base or 0.0))) if counterparts else None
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
                    label = "Cash paid to employees & statutory payroll"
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
    net_cash_change = round(net_operating + net_investing + net_financing, 2)

    # ---- Project / Funder (or SME Job / Cost Centre) Budget vs Actual ----
    proj_query = Project.query.order_by(Project.name)
    if selected_project:
        proj_query = proj_query.filter(Project.id == selected_project.id)
    elif selected_funder:
        proj_query = proj_query.filter(Project.funder_id == selected_funder.id)

    project_rows = []
    for p in proj_query.all():
        p_lines = (
            JournalLine.query.join(JournalEntry)
            .filter(
                JournalLine.project_id == p.id,
                JournalEntry.entry_date >= period_start,
                JournalEntry.entry_date <= period_end,
            )
            .all()
        )
        p_income = round(sum(float(l.credit_base or 0.0) - float(l.debit_base or 0.0) for l in p_lines if l.account and l.account.type == "Income"), 2)
        p_expense = round(sum(float(l.debit_base or 0.0) - float(l.credit_base or 0.0) for l in p_lines if l.account and l.account.type == "Expense"), 2)
        p_budget = round(float(p.budget or 0.0), 2)
        p_reserved = round(float(p.reserved_funds or 0.0), 2)
        p_cum_spent = round(float(p.actual_spent or 0.0), 2)
        p_available = round(p_budget - p_cum_spent - p_reserved, 2)
        util_pct = round((p_cum_spent / p_budget) * 100.0, 1) if p_budget > 0 else None
        project_rows.append({
            "id": str(p.id),
            "name": p.name,
            "funder_name": p.funder.name if p.funder else "Unrestricted / General",
            "is_restricted": bool(p.is_restricted),
            "budget": p_budget,
            "period_income": p_income,
            "period_expense": p_expense,
            "cum_spent": p_cum_spent,
            "reserved": p_reserved,
            "available": p_available,
            "utilisation_pct": util_pct,
        })

    top_expenses = sorted(expense_rows, key=lambda r: r["current"], reverse=True)[:5]
    top_incomes = sorted(income_rows, key=lambda r: r["current"], reverse=True)[:5]

    return {
        "currency_code": cur_code,
        "currency_symbol": cur_sym,
        "period_start": period_start,
        "period_end": period_end,
        "prior_start": prior_start,
        "prior_end": prior_end,
        "scope_label": (
            f"Project: {selected_project.name}"
            if selected_project
            else (f"Funder: {selected_funder.name}" if selected_funder else "Organisation-Wide")
        ),
        "income_rows": income_rows,
        "expense_rows": expense_rows,
        "total_income": total_income,
        "total_expense": total_expense,
        "net_result": net_result,
        "prior_total_income": prior_total_income,
        "prior_total_expense": prior_total_expense,
        "prior_net_result": prior_net_result,
        "income_variance": round(total_income - prior_total_income, 2),
        "income_variance_pct": _pct_change(total_income, prior_total_income),
        "expense_variance": round(total_expense - prior_total_expense, 2),
        "expense_variance_pct": _pct_change(total_expense, prior_total_expense),
        "margin_pct": round((net_result / total_income) * 100.0, 1) if total_income > 0 else None,
        "top_expenses": top_expenses,
        "top_incomes": top_incomes,
        "balance_sheet": {
            "assets": bs_assets,
            "liabilities": bs_liabilities,
            "equity": bs_equity,
            "retained_surplus": retained_surplus,
            "total_assets": total_assets,
            "total_liabilities": total_liabilities,
            "total_equity": total_equity,
            "balanced": abs(total_assets - (total_liabilities + total_equity)) <= 0.05,
        },
        "cash_flow": {
            "operating_rows": op_rows,
            "investing_rows": inv_rows,
            "financing_rows": fin_rows,
            "net_operating": net_operating,
            "net_investing": net_investing,
            "net_financing": net_financing,
            "net_change": net_cash_change,
            "opening_cash": opening_cash,
            "closing_cash": closing_cash,
            "reconciled": abs(round(opening_cash + net_cash_change, 2) - closing_cash) <= 0.05,
        },
        "project_rows": project_rows,
        "total_project_budget": round(sum(r["budget"] for r in project_rows), 2),
        "total_project_spent": round(sum(r["cum_spent"] for r in project_rows), 2),
        "total_project_reserved": round(sum(r["reserved"] for r in project_rows), 2),
        "total_project_available": round(sum(r["available"] for r in project_rows), 2),
    }


def _snapshot_prompt_digest(org, report, snap: dict[str, Any]) -> str:
    """Compact, PII-free aggregate financial summary passed to the AI drafter."""
    sym = snap["currency_symbol"]
    is_sme = bool(org and org.is_sme)
    surplus_label = "Net Profit / (Loss)" if is_sme else "Net Surplus / (Deficit)"
    lines = [
        f"Organisation Mode: {'SME / Commercial Business' if is_sme else 'NGO / Charity'}",
        f"Jurisdiction & Reporting Currency: {'United Kingdom (GBP)' if (org and org.is_uk) else 'Nigeria (NGN)'} ({snap['currency_code']})",
        f"Report Type: {report_type_meta(report.report_type, org)['label']}",
        f"Report Title: {report.title}",
        f"Audience: {report.audience or report_type_meta(report.report_type, org)['default_audience']}",
        f"Reporting Period: {snap['period_start'].strftime('%d %b %Y')} to {snap['period_end'].strftime('%d %b %Y')} ({snap['scope_label']})",
        "",
        "VERIFIED GENERAL LEDGER FIGURES (DO NOT ALTER OR INVENT ANY NUMBERS):",
        f"- Total {'Revenue / Income' if is_sme else 'Income & Grants'}: {_fmt_money(snap['total_income'], sym)}"
        + (f" (Prior Year: {_fmt_money(snap['prior_total_income'], sym)}, Change: {snap['income_variance_pct']:+.1f}%)" if snap["income_variance_pct"] is not None else ""),
        f"- Total {'Operating Expenses' if is_sme else 'Expenditure'}: {_fmt_money(snap['total_expense'], sym)}"
        + (f" (Prior Year: {_fmt_money(snap['prior_total_expense'], sym)}, Change: {snap['expense_variance_pct']:+.1f}%)" if snap["expense_variance_pct"] is not None else ""),
        f"- {surplus_label}: {_fmt_money(snap['net_result'], sym)}"
        + (f" (Margin: {snap['margin_pct']:.1f}%)" if snap["margin_pct"] is not None else ""),
        f"- Closing Cash & Bank Balance: {_fmt_money(snap['cash_flow']['closing_cash'], sym)} (Opening: {_fmt_money(snap['cash_flow']['opening_cash'], sym)}, Net Cash Flow: {_fmt_money(snap['cash_flow']['net_change'], sym)})",
        f"- Balance Sheet Position: Total Assets {_fmt_money(snap['balance_sheet']['total_assets'], sym)}, Total Liabilities {_fmt_money(snap['balance_sheet']['total_liabilities'], sym)}, Total {'Equity' if is_sme else 'Funds & Reserves'} {_fmt_money(snap['balance_sheet']['total_equity'], sym)}",
    ]
    if snap["top_incomes"]:
        top_inc_str = ", ".join(f"{r['name']} ({_fmt_money(r['current'], sym)})" for r in snap["top_incomes"])
        lines.append(f"- Top Income Lines: {top_inc_str}")
    if snap["top_expenses"]:
        top_exp_str = ", ".join(f"{r['name']} ({_fmt_money(r['current'], sym)})" for r in snap["top_expenses"])
        lines.append(f"- Top Expense Lines: {top_exp_str}")
    if snap["project_rows"]:
        proj_lbl = "Jobs / Cost Centres" if is_sme else "Projects / Grants"
        lines.append(f"- {proj_lbl} ({len(snap['project_rows'])} tracked, Total Budget {_fmt_money(snap['total_project_budget'], sym)}, Cumulative Spent {_fmt_money(snap['total_project_spent'], sym)}, Available {_fmt_money(snap['total_project_available'], sym)}):")
        for pr in snap["project_rows"][:6]:
            u = f"{pr['utilisation_pct']:.1f}% utilised" if pr["utilisation_pct"] is not None else "no budget set"
            lines.append(
                f"  * {pr['name']} ({pr['funder_name']}): Budget {_fmt_money(pr['budget'], sym)}, Period Spend {_fmt_money(pr['period_expense'], sym)}, Cumulative Spend {_fmt_money(pr['cum_spent'], sym)} ({u})"
            )
    if report.kpis:
        lines.append("- Reported Key Performance Indicators:")
        for k in report.kpis[:8]:
            lines.append(f"  * {k['label']}: Target {k['target'] or 'N/A'} | Actual {k['actual'] or 'N/A'} {('(' + k['notes'] + ')') if k['notes'] else ''}")
    if org and org.books_locked_until:
        lines.append(f"- Accounting Period Lock: Books closed and locked through {org.books_locked_until.strftime('%d %b %Y')}.")
    return "\n".join(lines)


def _call_gemini_text(system_prompt: str, user_prompt: str, max_tokens: int = 1200) -> str | None:
    api_key = (os.environ.get("GEMINI_API_KEY") or "").strip()
    if not api_key:
        return None
    model = (os.environ.get("GEMINI_MODEL") or "gemini-3.5-flash-lite").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": 0.35, "maxOutputTokens": max_tokens},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=LLM_TIMEOUT_SECONDS) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        candidates = data.get("candidates") or []
        if not candidates:
            return None
        parts = (candidates[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts).strip()
        return text or None
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as exc:
        log.warning("Gemini narrative draft call failed, using structured fallback: %s", exc)
        return None


def _structured_fallback_section(org, report, snap: dict[str, Any], section_key: str, notes: str = "") -> str:
    """Ledger-grounded, well-written fallback draft when no live LLM key is configured."""
    sym = snap["currency_symbol"]
    is_sme = bool(org and org.is_sme)
    is_uk = bool(org and org.is_uk)
    org_name = org.name if org else "The Organisation"
    p_start = snap["period_start"].strftime("%d %B %Y")
    p_end = snap["period_end"].strftime("%d %B %Y")
    inc_str = _fmt_money(snap["total_income"], sym)
    exp_str = _fmt_money(snap["total_expense"], sym)
    net_str = _fmt_money(snap["net_result"], sym)
    cash_str = _fmt_money(snap["cash_flow"]["closing_cash"], sym)
    open_cash_str = _fmt_money(snap["cash_flow"]["opening_cash"], sym)
    notes_clean = (notes or "").strip()

    if section_key == "executive_summary":
        result_word = (
            ("net profit" if snap["net_result"] >= 0 else "net loss")
            if is_sme
            else ("net surplus" if snap["net_result"] >= 0 else "net deficit")
        )
        para1 = (
            f"This report presents the financial and operational performance of {org_name} for the period "
            f"{p_start} to {p_end} ({snap['scope_label']}). During the period, total "
            f"{'revenue' if is_sme else 'income and grant receipts'} reached {inc_str} against total "
            f"{'operating expenses' if is_sme else 'expenditure'} of {exp_str}, resulting in a {result_word} of {net_str}."
        )
        para2 = (
            f"As of {p_end}, {org_name} maintained a closing cash and bank position of {cash_str} "
            f"(compared to {open_cash_str} at the start of the period), with total assets standing at "
            f"{_fmt_money(snap['balance_sheet']['total_assets'], sym)}."
        )
        if notes_clean:
            para2 += f"\n\nKey period highlights noted by the team:\n{notes_clean}"
        return f"{para1}\n\n{para2}"

    if section_key == "activities_achievements":
        if is_sme:
            base = (
                f"Across {p_start} to {p_end}, {org_name} focused on client delivery, operational efficiency, and revenue execution."
            )
        else:
            base = (
                f"During the reporting period ({p_start} to {p_end}), {org_name} advanced programme implementation across its funded initiatives "
                f"while maintaining strict donor accountability."
            )
        extras = []
        if snap["project_rows"]:
            proj_names = ", ".join(p["name"] for p in snap["project_rows"][:5])
            extras.append(
                f"Active {'jobs and cost centres' if is_sme else 'projects and grant programmes'} tracked in Acquiral during this period included: {proj_names}."
            )
        if report.kpis:
            kpi_lines = "\n".join(
                f"- {k['label']}: Actual {k['actual'] or 'recorded'} vs. Target {k['target'] or 'N/A'}"
                + (f" — {k['notes']}" if k["notes"] else "")
                for k in report.kpis
            )
            extras.append(f"Summary of tracked performance indicators:\n{kpi_lines}")
        if notes_clean:
            extras.append(f"Team activity notes and deliverables:\n{notes_clean}")
        else:
            extras.append(
                "[Edit in Word before final circulation: add specific client deliveries, field milestones, or beneficiary stories for this period.]"
            )
        return "\n\n".join([base] + extras)

    if section_key == "financial_commentary":
        parts = []
        inc_var_note = ""
        if snap["income_variance_pct"] is not None:
            inc_var_note = f" ({snap['income_variance_pct']:+.1f}% compared with the prior-year period of {_fmt_money(snap['prior_total_income'], sym)})"
        exp_var_note = ""
        if snap["expense_variance_pct"] is not None:
            exp_var_note = f" ({snap['expense_variance_pct']:+.1f}% compared with the prior-year period of {_fmt_money(snap['prior_total_expense'], sym)})"

        parts.append(
            f"Total {'revenue' if is_sme else 'income'} for the period was {inc_str}{inc_var_note}, while total "
            f"{'expenses' if is_sme else 'expenditure'} amounted to {exp_str}{exp_var_note}. "
            f"The resulting {'net profit/(loss)' if is_sme else 'net surplus/(deficit)'} was {net_str}."
        )
        if snap["top_expenses"]:
            top_e = "; ".join(f"{r['name']} ({_fmt_money(r['current'], sym)})" for r in snap["top_expenses"][:3])
            parts.append(f"The largest expenditure categories during the period were: {top_e}.")
        if snap["project_rows"] and snap["total_project_budget"] > 0:
            overall_u = round((snap["total_project_spent"] / snap["total_project_budget"]) * 100.0, 1)
            parts.append(
                f"Across tracked {'jobs/cost centres' if is_sme else 'projects/grants'}, cumulative expenditure stands at "
                f"{_fmt_money(snap['total_project_spent'], sym)} against total budgets of {_fmt_money(snap['total_project_budget'], sym)} "
                f"({overall_u:.1f}% overall utilisation), with {_fmt_money(snap['total_project_reserved'], sym)} committed via approved Purchase Orders "
                f"and {_fmt_money(snap['total_project_available'], sym)} remaining available."
            )
        parts.append(
            f"Net cash movement from operating activities was {_fmt_money(snap['cash_flow']['net_operating'], sym)}, "
            f"bringing closing cash and bank balances to {cash_str}."
        )
        if notes_clean:
            parts.append(f"Additional variance explanations:\n{notes_clean}")
        return "\n\n".join(parts)

    if section_key == "challenges_risks":
        base = (
            f"Management actively monitored operational, liquidity, and compliance risks throughout {p_start} to {p_end}."
            if is_sme
            else f"Programme and finance leadership monitored grant execution, procurement timelines, and compliance risks throughout {p_start} to {p_end}."
        )
        if notes_clean:
            return f"{base}\n\nKey challenges and mitigation actions:\n{notes_clean}"
        return (
            f"{base}\n\n"
            f"- Financial & Liquidity Monitoring: Cash balances ({cash_str}) and {'receivables aging' if is_sme else 'donor disbursement schedules'} are reviewed regularly to prevent funding gaps.\n"
            f"- Cost Control: All major disbursements follow budget checks and maker-checker Purchase Order approval controls.\n"
            f"[Edit in Word to document any specific period risks, supplier/field delays, or FX pressures and mitigations.]"
        )

    if section_key == "governance_compliance":
        reg_note = (
            "UK HMRC PAYE RTI / P32 statutory payroll and HMRC 9-Box MTD VAT obligations"
            if is_uk
            else "Nigeria Tax Act 2025 PAYE / Pension / NHF statutory payroll and FIRS VAT obligations"
        )
        lock_note = (
            f"Accounting periods through {org.books_locked_until.strftime('%d %B %Y')} are formally closed and locked against retrospective modification."
            if (org and org.books_locked_until)
            else "Period closing locks are available under Governance & Backup to freeze completed financial periods."
        )
        extra = (
            "Restricted donor funds are ring-fenced by Funder and Project in Acquiral, and Purchase Orders enforce budget availability prior to commitment."
            if not is_sme
            else "Internal financial controls enforce balanced double-entry posting, documented approval workflows, and segregation of duties."
        )
        body = (
            f"{org_name} maintains its financial records in Acquiral with an immutable SHA-256 hash-chained Audit Trail covering ledger postings, "
            f"approvals, and user actions. {extra} {lock_note} Statutory filings covering {reg_note} are tracked alongside full-organisation backup archives."
        )
        if notes_clean:
            body += f"\n\nAdditional governance notes:\n{notes_clean}"
        return body

    # outlook_next_steps
    base = (
        f"Entering the next reporting period following {p_end}, {org_name} will prioritise disciplined cash management, "
        f"{'commercial pipeline conversion, margin improvement, and timely receivables collection' if is_sme else 'timely grant implementation, beneficiary impact delivery, and transparent donor reporting'}."
    )
    if notes_clean:
        return f"{base}\n\nPlanned priorities:\n{notes_clean}"
    return (
        f"{base}\n\n"
        f"- Execute scheduled {'client deliveries and recurring billing' if is_sme else 'programme milestones and field disbursements'} within approved budgets.\n"
        f"- Complete monthly bank reconciliations and period close reviews promptly.\n"
        f"[Edit in Word to add specific next-quarter targets, upcoming grant proposals, or strategic initiatives.]"
    )


def draft_narrative_with_ai(
    org,
    report,
    snap: dict[str, Any],
    section_key: str | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Draft one narrative section (or all 6 sections) grounded in `snap`.

    Returns `{"sections": {key: text, ...}, "engine": "gemini" | "structured"}`.
    """
    is_sme = bool(org and org.is_sme)
    schema = section_schema(is_sme)
    valid_keys = [s["key"] for s in schema]
    target_keys = [section_key] if (section_key in valid_keys) else valid_keys

    digest = _snapshot_prompt_digest(org, report, snap)
    sys_prompt = (
        "You are an expert Chartered Accountant and institutional report writer assisting an organisation using Acquiral. "
        "Write clear, authoritative, formal-yet-readable British English prose suitable for an editable Microsoft Word report. "
        "CRITICAL RULES:\n"
        "1. NEVER invent, alter, or estimate any financial number. Cite ONLY the exact verified figures provided in the ledger summary.\n"
        "2. Do NOT use markdown headings (#) or markdown bold (**); return clean plain paragraphs (simple '- ' bullet lines are fine where helpful) because the output goes directly into formatted Word (.docx) document sections.\n"
        "3. Strictly match the organisation mode (NGO / Charity donor tone vs SME / Commercial board tone) and jurisdiction.\n"
        "4. Where qualitative context wasn't supplied in the team's notes, keep commentary honest and note clearly where the team may add specific operational detail during Word review."
    )

    if len(target_keys) == 1:
        sec_meta = next(s for s in schema if s["key"] == target_keys[0])
        user_prompt = (
            f"{digest}\n\n"
            f"TASK: Draft ONLY the section '{sec_meta['title']}'.\n"
            f"Section guidance: {sec_meta['hint']}\n"
            f"Team's qualitative notes / bullet points (incorporate naturally if provided):\n"
            f"{(notes or '').strip() or '(No extra notes provided — ground draft in the verified ledger snapshot above.)'}\n\n"
            "Write 2 to 3 crisp, executive-ready paragraphs (approx. 140–240 words). Plain text only, no heading line."
        )
        llm_text = _call_gemini_text(sys_prompt, user_prompt, max_tokens=700)
        if llm_text:
            return {"sections": {target_keys[0]: llm_text.strip()}, "engine": "gemini"}
        return {
            "sections": {target_keys[0]: _structured_fallback_section(org, report, snap, target_keys[0], notes)},
            "engine": "structured",
        }

    # Draft ALL sections in one structured JSON call to Gemini (fast & cohesive!)
    section_desc = "\n".join(f'- "{s["key"]}" ({s["title"]}): {s["hint"]}' for s in schema)
    user_prompt = (
        f"{digest}\n\n"
        f"Team's qualitative notes / highlights for this period:\n"
        f"{(notes or '').strip() or '(No extra notes provided — produce a cohesive, honest draft grounded strictly in the verified ledger figures above.)'}\n\n"
        f"TASK: Return a valid JSON object (no markdown fences) with EXACTLY these 6 string keys:\n{section_desc}\n\n"
        "Each value should be 2 concise, polished paragraphs (110–190 words) of plain text (no markdown # or **). "
        "Every number mentioned MUST match the verified ledger figures exactly."
    )
    raw = _call_gemini_text(sys_prompt, user_prompt, max_tokens=2200)
    if raw:
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.strip("`")
            if cleaned.lower().startswith("json"):
                cleaned = cleaned[4:].strip()
        try:
            parsed = json.loads(cleaned)
            if isinstance(parsed, dict) and all(k in parsed and isinstance(parsed[k], str) for k in valid_keys):
                return {"sections": {k: parsed[k].strip() for k in valid_keys}, "engine": "gemini"}
        except ValueError:
            log.warning("Gemini full-report JSON parse failed; falling back to structured draft.")

    return {
        "sections": {k: _structured_fallback_section(org, report, snap, k, notes) for k in valid_keys},
        "engine": "structured",
    }
