import uuid
from datetime import date, datetime

from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file
from flask_login import login_required, current_user

from app.extensions import db
from app.decorators import admin_required
from app.models.accounting import Account, Project, JournalEntry, JournalLine, bank_overdraft_warning
from app.models.audit import record_audit
from app.models.assets import FixedAsset, ASSET_CATEGORIES, ASSET_STATUSES
from app.reports.pdf_export import generate_report_pdf
from app.reports.excel_export import generate_report_excel

assets_bp = Blueprint("assets", __name__, url_prefix="/assets")


def _parse_uuid(val):
    if not val:
        return None
    if isinstance(val, uuid.UUID):
        return val
    try:
        return uuid.UUID(str(val))
    except (ValueError, AttributeError, TypeError):
        return None


@assets_bp.route("")
@login_required
def assets_list():
    assets = FixedAsset.query.order_by(FixedAsset.acquisition_date.desc()).all()
    rows = []
    total_cost = total_nbv = total_acc_dep = 0.0
    for a in assets:
        acc_dep = a.accumulated_depreciation()
        nbv = a.net_book_value()
        rows.append({"asset": a, "acc_dep": acc_dep, "nbv": nbv})
        if a.status != "Disposed":
            total_cost += a.cost
            total_nbv += nbv
            total_acc_dep += acc_dep
    return render_template("assets/assets.html", rows=rows, total_cost=total_cost, total_nbv=total_nbv,
                            total_acc_dep=total_acc_dep, today=date.today().isoformat())


@assets_bp.route("/new", methods=["GET", "POST"])
@login_required
def asset_new():
    all_projects = Project.query.filter_by(active=True).order_by(Project.name).all()
    bank_accounts = Account.query.filter_by(is_cash_or_bank=True, active=True).order_by(Account.code).all()
    if request.method == "POST":
        name = request.form["name"].strip()
        category = request.form["category"]
        cost = float(request.form.get("cost") or 0)
        salvage_value = float(request.form.get("salvage_value") or 0)
        useful_life_years = int(request.form.get("useful_life_years") or 5)
        acquisition_date = datetime.strptime(request.form["acquisition_date"], "%Y-%m-%d").date()
        project_id = _parse_uuid(request.form.get("project_id"))
        serial_number = request.form.get("serial_number", "").strip()
        custodian = request.form.get("custodian", "").strip()
        location = request.form.get("location", "").strip()
        paid_from = request.form.get("paid_from")  # account id, 'payable', or 'none'

        rate = 1.0
        credit_account = None
        if paid_from == "payable":
            credit_account = Account.query.filter_by(organization_id=current_user.organization_id, code="2000").first()
        elif paid_from and paid_from != "none":
            paid_from_id = _parse_uuid(paid_from)
            credit_account = Account.query.filter_by(
                organization_id=current_user.organization_id, id=paid_from_id
            ).first() if paid_from_id else None
            if not credit_account or not credit_account.is_cash_or_bank:
                flash("Choose a valid account to pay from.", "error")
                return render_template("assets/asset_form.html", categories=ASSET_CATEGORIES.keys(), projects=all_projects,
                                        bank_accounts=bank_accounts, today=date.today().isoformat())
            org = current_user.organization
            if credit_account.currency != org.currency_code:
                rate = request.form.get("exchange_rate", type=float) or 0
                if rate <= 0:
                    flash(f"Enter the {org.currency_name} exchange rate for {credit_account.name} ({credit_account.currency}).", "error")
                    return render_template("assets/asset_form.html", categories=ASSET_CATEGORIES.keys(), projects=all_projects,
                                            bank_accounts=bank_accounts, today=date.today().isoformat())

        asset = FixedAsset(
            organization_id=current_user.organization_id,
            name=name, category=category, cost=cost, salvage_value=salvage_value,
            useful_life_years=useful_life_years, acquisition_date=acquisition_date,
            project_id=project_id if project_id else None,
            serial_number=serial_number, custodian=custodian, location=location,
            last_depreciated_on=acquisition_date,
        )
        db.session.add(asset)
        db.session.flush()

        if credit_account and cost > 0:
            lock_err = current_user.organization.period_lock_error(acquisition_date)
            if lock_err:
                db.session.rollback()
                flash(lock_err, "error")
                return render_template("assets/asset_form.html", categories=ASSET_CATEGORIES.keys(), projects=all_projects,
                                       bank_accounts=bank_accounts, today=date.today().isoformat())
            # FixedAsset.cost is always recorded in Naira, so if paid from a
            # foreign-currency account, the native amount actually debited
            # is cost / rate. Not rounded here -- rounding this
            # intermediate value before multiplying back by rate for
            # credit_base would introduce a mismatch against the NGN cost
            # above (the same fix ported from the single-tenant app's
            # journal-entry logic). Round only the final compared totals.
            native_amount = (cost / rate) if rate else cost
            asset_account = Account.query.filter_by(
                organization_id=current_user.organization_id, code=ASSET_CATEGORIES[category]
            ).first()
            entry = JournalEntry(
                organization_id=current_user.organization_id,
                entry_date=acquisition_date,
                memo=f"Acquisition of fixed asset: {name}",
                reference=serial_number, source="asset", created_by=current_user.id,
                lines=[
                    JournalLine(organization_id=current_user.organization_id,
                                account_id=asset_account.id, project_id=asset.project_id,
                                debit=cost, credit=0, description=f"Purchase of {name}"),
                    JournalLine(organization_id=current_user.organization_id,
                                account_id=credit_account.id, project_id=asset.project_id,
                                debit=0, credit=native_amount, exchange_rate=rate,
                                description=f"Payment for {name}" if paid_from != "payable" else f"Payable for {name}"),
                ],
            )
            db.session.add(entry)
            db.session.flush()
            asset.acquisition_entry_id = entry.id

        record_audit(
            "Assets", "asset_created",
            entity_type="FixedAsset", entity_id=asset.id, entity_label=asset.name,
            details=f"Added fixed asset '{asset.name}' ({category}, cost {cost:,.2f}).",
        )
        db.session.commit()
        flash("Fixed asset added.", "success")
        od_warn = bank_overdraft_warning(credit_account)
        if od_warn:
            flash(od_warn, "warning")
        return redirect(url_for("assets.assets_list"))

    return render_template("assets/asset_form.html", categories=ASSET_CATEGORIES.keys(), projects=all_projects,
                            bank_accounts=bank_accounts, today=date.today().isoformat())


@assets_bp.route("/<uuid:asset_id>/dispose", methods=["POST"])
@login_required
@admin_required
def asset_dispose(asset_id):
    asset = FixedAsset.query.filter_by(id=asset_id).first_or_404()
    disposal_date = datetime.strptime(request.form["disposal_date"], "%Y-%m-%d").date()
    disposal_value = float(request.form.get("disposal_value") or 0)
    asset.status = "Disposed"
    asset.disposal_date = disposal_date
    asset.disposal_value = disposal_value
    record_audit(
        "Assets", "asset_disposed",
        entity_type="FixedAsset", entity_id=asset.id, entity_label=asset.name,
        details=f"Marked '{asset.name}' as disposed on {disposal_date.isoformat()} (value {disposal_value:,.2f}).",
    )
    db.session.commit()
    flash(f"{asset.name} marked as disposed.", "success")
    return redirect(url_for("assets.assets_list"))


@assets_bp.route("/run-depreciation", methods=["POST"])
@login_required
def run_depreciation():
    as_of = datetime.strptime(request.form["as_of"], "%Y-%m-%d").date()
    lock_err = current_user.organization.period_lock_error(as_of)
    if lock_err:
        flash(lock_err, "error")
        return redirect(url_for("assets.assets_list"))
    assets = FixedAsset.query.filter(FixedAsset.status != "Disposed").all()

    lines = []
    total = 0.0
    for a in assets:
        prior = a.accumulated_depreciation(a.last_depreciated_on) if a.last_depreciated_on else 0.0
        current = a.accumulated_depreciation(as_of)
        delta = round(current - prior, 2)
        if delta > 0:
            asset_account = Account.query.filter_by(
                organization_id=current_user.organization_id, code=ASSET_CATEGORIES[a.category]
            ).first()
            lines.append((a, asset_account, delta))
            total += delta
            a.last_depreciated_on = as_of

    if not lines:
        flash("No depreciation to post for that date (already up to date, or no depreciable assets).", "error")
        return redirect(url_for("assets.assets_list"))

    dep_expense = Account.query.filter_by(organization_id=current_user.organization_id, code="5850").first()
    acc_dep = Account.query.filter_by(organization_id=current_user.organization_id, code="1580").first()

    journal_lines = [
        JournalLine(organization_id=current_user.organization_id,
                    account_id=dep_expense.id, project_id=a.project_id, debit=delta, credit=0,
                    description=f"Depreciation: {a.name}")
        for a, _, delta in lines
    ] + [
        JournalLine(organization_id=current_user.organization_id,
                    account_id=acc_dep.id, project_id=a.project_id, debit=0, credit=delta,
                    description=f"Accumulated depreciation: {a.name}")
        for a, _, delta in lines
    ]

    entry = JournalEntry(organization_id=current_user.organization_id,
                          entry_date=as_of, memo=f"Depreciation run to {as_of}", source="depreciation",
                          created_by=current_user.id, lines=journal_lines)
    db.session.add(entry)
    record_audit(
        "Assets", "depreciation_posted",
        entity_type="JournalEntry", entity_label=f"Depreciation to {as_of.isoformat()}",
        details=f"Posted depreciation of {total:,.2f} across {len(lines)} asset(s).",
    )
    db.session.commit()
    sym = current_user.organization.currency_symbol
    flash(f"Posted depreciation of {sym}{total:,.2f} across {len(lines)} asset(s).", "success")
    return redirect(url_for("assets.assets_list"))


@assets_bp.route("/reports/asset-register")
@login_required
def report_asset_register():
    assets = FixedAsset.query.filter_by(organization_id=current_user.organization_id).order_by(FixedAsset.category, FixedAsset.name).all()
    rows = [{"asset": a, "acc_dep": a.accumulated_depreciation(), "nbv": a.net_book_value()} for a in assets]
    total_cost = sum(r["asset"].cost for r in rows if r["asset"].status != "Disposed")
    total_acc_dep = sum(r["acc_dep"] for r in rows if r["asset"].status != "Disposed")
    total_nbv = sum(r["nbv"] for r in rows if r["asset"].status != "Disposed")
    return render_template("assets/report_asset_register.html", rows=rows, total_cost=total_cost,
                           total_acc_dep=total_acc_dep, total_nbv=total_nbv)


@assets_bp.route("/reports/asset-register/export/<fmt>")
@login_required
def report_asset_register_export(fmt):
    org = current_user.organization
    cur = org.currency_code
    assets = FixedAsset.query.filter_by(organization_id=org.id).order_by(FixedAsset.category, FixedAsset.name).all()
    headers = ["Asset", "Category", "Acquired", f"Cost ({cur})", f"Acc. Dep. ({cur})", f"NBV ({cur})", "Custodian", "Status"]
    out_rows = []
    total_cost = total_acc_dep = total_nbv = 0.0
    for a in assets:
        acc_dep = round(a.accumulated_depreciation(), 2)
        nbv = round(a.net_book_value(), 2)
        cost = round(a.cost or 0.0, 2)
        if a.status != "Disposed":
            total_cost += cost
            total_acc_dep += acc_dep
            total_nbv += nbv
        out_rows.append([
            a.name, a.category or "", a.acquisition_date.isoformat() if a.acquisition_date else "",
            cost, acc_dep, nbv, a.custodian or "—", a.status or "",
        ])
    totals_row = ["Total (active assets)", "", "", round(total_cost, 2), round(total_acc_dep, 2), round(total_nbv, 2), "", ""]
    subtitle = f"As of {date.today().strftime('%d %b %Y')}"

    if fmt == "pdf":
        orientation = request.args.get("orientation", "").strip().lower() or "landscape"
        pdf_rows = [
            [r[0], r[1], r[2], f"{r[3]:,.2f}", f"{r[4]:,.2f}", f"{r[5]:,.2f}", r[6], r[7]]
            for r in out_rows
        ]
        pdf_totals = ["Total (active assets)", "", "", f"{total_cost:,.2f}", f"{total_acc_dep:,.2f}", f"{total_nbv:,.2f}", "", ""]
        buf = generate_report_pdf("Fixed Asset Register", subtitle, headers, pdf_rows, pdf_totals,
                                  org_name=org.name, orientation=orientation)
        return send_file(buf, mimetype="application/pdf", as_attachment=True,
                         download_name=f"asset-register-{date.today().isoformat()}.pdf")
    if fmt == "xlsx":
        buf = generate_report_excel("Fixed Asset Register", subtitle, headers, out_rows, totals_row,
                                    numeric_columns={3, 4, 5}, org_name=org.name)
        return send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         as_attachment=True, download_name=f"asset-register-{date.today().isoformat()}.xlsx")
    flash("Unknown export format.", "error")
    return redirect(url_for("assets.report_asset_register"))
