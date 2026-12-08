import uuid
from datetime import date, datetime

from collections import defaultdict
from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file
from flask_login import login_required, current_user

from app.extensions import db
from app.decorators import admin_required
from app.models.accounting import Account, JournalEntry, JournalLine, Project, validate_project_budget, bank_overdraft_warning
from app.models.audit import record_audit
from app.models.invoicing import CatalogItem
from app.models.purchasing import (
    Vendor, Bill, BillLine, BillSettlement, next_bill_number,
    PurchaseOrder, POLine, POAuditTrail, next_po_number,
    PO_STATUSES, PO_STATUS_LABELS, PO_STATUS_BADGES,
)
from app.pdf.invoice_pdf import generate_statement_pdf
from app.reports.pdf_export import generate_report_pdf
from app.reports.excel_export import generate_report_excel

purchasing_bp = Blueprint("purchasing", __name__)


def _parse_uuid(val):
    if not val:
        return None
    if isinstance(val, uuid.UUID):
        return val
    try:
        return uuid.UUID(str(val))
    except (ValueError, AttributeError, TypeError):
        return None


def _expense_accounts():
    """Categories a bill line can be charged to -- Expense accounts, plus
    non-cash Asset accounts (e.g. Office Equipment) for a bill representing
    an equipment purchase on credit. Deliberately excludes cash/bank
    accounts: those are what a bill gets PAID FROM, not charged to."""
    return (Account.query
            .filter(Account.type.in_(["Expense", "Asset"]))
            .filter_by(active=True, is_cash_or_bank=False)
            .order_by(Account.code).all())


# ---------------------------------------------------------------------------
# Vendors
# ---------------------------------------------------------------------------

@purchasing_bp.route("/vendors", methods=["GET", "POST"])
@login_required
def vendors_list():
    if request.method == "POST":
        name = request.form["name"].strip()
        if name and not Vendor.query.filter_by(name=name).first():
            db.session.add(Vendor(
                organization_id=current_user.organization_id,
                name=name, email=request.form.get("email", "").strip(),
                phone=request.form.get("phone", "").strip(),
                address=request.form.get("address", "").strip(),
                notes=request.form.get("notes", "").strip(),
            ))
            db.session.commit()
            flash("Vendor added.", "success")
        else:
            flash("Enter a name; it must not already exist.", "error")
        return redirect(url_for("purchasing.vendors_list"))
    vendors = Vendor.query.order_by(Vendor.name).all()
    return render_template("purchasing/vendors.html", vendors=vendors)


@purchasing_bp.route("/vendors/<uuid:vendor_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def vendor_edit(vendor_id):
    vendor = Vendor.query.filter_by(id=vendor_id).first_or_404()
    if request.method == "POST":
        vendor.name = request.form["name"].strip()
        vendor.email = request.form.get("email", "").strip()
        vendor.phone = request.form.get("phone", "").strip()
        vendor.address = request.form.get("address", "").strip()
        vendor.notes = request.form.get("notes", "").strip()
        vendor.active = bool(request.form.get("active"))
        db.session.commit()
        flash("Vendor updated.", "success")
        return redirect(url_for("purchasing.vendors_list"))
    return render_template("purchasing/vendor_edit.html", vendor=vendor)


# ---------------------------------------------------------------------------
# Bills
# ---------------------------------------------------------------------------

@purchasing_bp.route("/bills")
@login_required
def bills_list():
    bills = Bill.query.order_by(Bill.bill_date.desc(), Bill.bill_number.desc()).all()
    outstanding_total = sum(b.balance_due for b in bills if b.status in ("open", "partial"))
    return render_template("purchasing/bills.html", bills=bills, outstanding_total=outstanding_total)


@purchasing_bp.route("/bills/new", methods=["GET", "POST"])
@login_required
def bill_new():
    vendors = Vendor.query.filter_by(active=True).order_by(Vendor.name).all()
    expense_accounts = _expense_accounts()
    if not vendors:
        flash("Add a vendor before entering a bill.", "error")
        return redirect(url_for("purchasing.vendors_list"))

    if request.method == "POST":
        vendor_id = _parse_uuid(request.form.get("vendor_id"))
        bill_date = datetime.strptime(request.form["bill_date"], "%Y-%m-%d").date()
        due_date_raw = request.form.get("due_date") or None
        due_date = datetime.strptime(due_date_raw, "%Y-%m-%d").date() if due_date_raw else None
        reference = request.form.get("reference", "").strip()
        notes = request.form.get("notes", "").strip()

        descriptions = request.form.getlist("description[]")
        account_ids = request.form.getlist("account_id[]")
        amounts = request.form.getlist("amount[]")

        lines = []
        for desc, acct_id, amt in zip(descriptions, account_ids, amounts):
            acct_uuid = _parse_uuid(acct_id)
            if not acct_uuid:
                continue
            amt_val = float(amt or 0)
            if amt_val <= 0:
                continue
            lines.append(BillLine(
                organization_id=current_user.organization_id,
                account_id=acct_uuid, description=desc.strip(), amount=amt_val,
            ))

        if not vendor_id:
            flash("Choose a vendor.", "error")
        elif not lines:
            flash("Add at least one line with a category and amount.", "error")
        else:
            bill = Bill(
                organization_id=current_user.organization_id,
                bill_number=next_bill_number(current_user.organization_id),
                vendor_id=vendor_id, bill_date=bill_date, due_date=due_date,
                reference=reference, notes=notes, status="draft",
                created_by=current_user.id, lines=lines,
            )
            db.session.add(bill)
            db.session.commit()
            flash(f"Bill {bill.bill_number} created as a draft.", "success")
            return redirect(url_for("purchasing.bill_detail", bill_id=bill.id))

    catalog_items = CatalogItem.query.filter_by(active=True).order_by(CatalogItem.name).all()
    return render_template("purchasing/bill_form.html", vendors=vendors, expense_accounts=expense_accounts,
                            catalog_items=catalog_items, today=date.today().isoformat())


@purchasing_bp.route("/bills/<uuid:bill_id>")
@login_required
def bill_detail(bill_id):
    bill = Bill.query.filter_by(id=bill_id).first_or_404()
    bank_accounts = Account.query.filter_by(is_cash_or_bank=True, active=True).order_by(Account.code).all()
    return render_template("purchasing/bill_detail.html", bill=bill, bank_accounts=bank_accounts, today=date.today().isoformat())


@purchasing_bp.route("/bills/<uuid:bill_id>/approve", methods=["POST"])
@login_required
def bill_approve(bill_id):
    """Marks the bill approved and posts it to the books: Dr the expense
    (or asset) account(s) on each line, Cr Accounts Payable for the
    total. Deliberately separate from bill creation -- a draft bill can
    be edited/discarded freely with no accounting impact; only an
    approved bill hits the general ledger and becomes an outstanding
    payable, the same draft/posted split used for invoices."""
    bill = Bill.query.filter_by(id=bill_id).first_or_404()
    if bill.status != "draft":
        flash("Only a draft bill can be approved.", "error")
        return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))
    if not bill.lines:
        flash("Cannot approve a bill with no line items.", "error")
        return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))
    lock_err = current_user.organization.period_lock_error(bill.bill_date)
    if lock_err:
        flash(lock_err, "error")
        return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))

    ap_account = Account.query.filter_by(code="2000").first()
    org_id = current_user.organization_id

    lines = [
        JournalLine(organization_id=org_id, account_id=l.account_id, debit=l.amount, credit=0,
                    description=f"Bill {bill.bill_number} — {bill.vendor.name}: {l.description or l.account.name}")
        for l in bill.lines
    ]
    lines.append(JournalLine(organization_id=org_id, account_id=ap_account.id, debit=0, credit=bill.total,
                              description=f"Bill {bill.bill_number} — {bill.vendor.name}"))

    entry = JournalEntry(organization_id=org_id, entry_date=bill.bill_date,
                          memo=f"Bill {bill.bill_number} from {bill.vendor.name}",
                          reference=bill.reference or bill.bill_number, source="bill",
                          created_by=current_user.id, lines=lines)
    db.session.add(entry)
    db.session.flush()
    bill.approved_journal_entry_id = entry.id
    bill.status = "open"
    record_audit(
        "Purchasing", "bill_approved",
        entity_type="Bill", entity_id=bill.id, entity_label=bill.bill_number,
        details=f"Approved vendor bill {bill.bill_number} from {bill.vendor.name} ({bill.total:,.2f}).",
    )
    db.session.commit()
    flash(f"Bill {bill.bill_number} approved and posted to the journal.", "success")
    return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))


@purchasing_bp.route("/bills/<uuid:bill_id>/pay", methods=["POST"])
@login_required
def bill_pay(bill_id):
    """Records a full or partial payment against an approved Vendor Bill:
    Posts Dr Accounts Payable (2000), Cr Bank/Cash."""
    bill = Bill.query.filter_by(id=bill_id).first_or_404()
    if bill.status not in ("open", "partial") or bill.balance_due <= 0:
        flash("Only an open or partially paid bill with a remaining balance can be paid.", "error")
        return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))

    bank_acc_id = _parse_uuid(request.form.get("bank_account_id"))
    bank_acc = Account.query.filter_by(id=bank_acc_id).first() if bank_acc_id else None
    if not bank_acc or not bank_acc.is_cash_or_bank:
        flash("Choose which account to pay from.", "error")
        return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))

    pay_date_raw = (request.form.get("payment_date") or "").strip()
    try:
        pay_date = datetime.strptime(pay_date_raw, "%Y-%m-%d").date() if pay_date_raw else date.today()
    except ValueError:
        pay_date = date.today()

    org = current_user.organization
    lock_err = org.period_lock_error(pay_date)
    if lock_err:
        flash(lock_err, "error")
        return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))

    bal_due = bill.balance_due
    amt_raw = (request.form.get("amount") or "").strip()
    try:
        pay_amount = round(float(amt_raw), 2) if amt_raw else bal_due
    except ValueError:
        pay_amount = 0.0
    if pay_amount <= 0 or pay_amount > round(bal_due + 0.01, 2):
        flash(f"Enter a payment amount between 0.01 and the remaining balance ({org.currency_symbol}{bal_due:,.2f}).", "error")
        return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))
    pay_amount = min(pay_amount, bal_due)

    rate = 1.0
    if bank_acc.currency != org.currency_code:
        rate = request.form.get("exchange_rate", type=float) or 0
        if rate <= 0:
            flash(f"Enter the {org.currency_name} exchange rate for {bank_acc.name} ({bank_acc.currency}).", "error")
            return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))

    pay_ref = (request.form.get("reference") or "").strip()[:100] or bill.bill_number
    pay_notes = (request.form.get("notes") or "").strip()[:300] or None

    ap_account = Account.query.filter_by(code="2000").first()
    native_amount = (pay_amount / rate) if rate else pay_amount

    org_id = current_user.organization_id
    is_partial = pay_amount < bal_due
    entry = JournalEntry(
        organization_id=org_id, entry_date=pay_date,
        memo=f"{'Partial payment' if is_partial else 'Payment'} for {bill.bill_number} — {bill.vendor.name}",
        reference=pay_ref, source="bill_payment", created_by=current_user.id,
        lines=[
            JournalLine(organization_id=org_id, account_id=ap_account.id, debit=pay_amount, credit=0,
                        description=f"Payment: {bill.bill_number}"),
            JournalLine(organization_id=org_id, account_id=bank_acc.id, debit=0, credit=native_amount,
                        exchange_rate=rate, description=f"Payment: {bill.bill_number}"),
        ],
    )
    db.session.add(entry)
    db.session.flush()

    settlement = BillSettlement(
        organization_id=org_id,
        bill_id=bill.id,
        payment_date=pay_date,
        amount=pay_amount,
        bank_account_id=bank_acc.id,
        exchange_rate=rate,
        reference=pay_ref,
        notes=pay_notes,
        journal_entry_id=entry.id,
        created_by=current_user.id,
    )
    db.session.add(settlement)
    db.session.flush()

    bill.payment_journal_entry_id = entry.id
    remaining = round(bal_due - pay_amount, 2)
    if remaining <= 0.01:
        bill.status = "paid"
        bill.paid_date = pay_date
    else:
        bill.status = "partial"

    record_audit(
        "Purchasing", "bill_partial_payment" if remaining > 0.01 else "bill_paid",
        entity_type="Bill", entity_id=bill.id, entity_label=bill.bill_number,
        details=f"Paid {org.currency_symbol}{pay_amount:,.2f} on bill {bill.bill_number} ({bill.vendor.name}) from {bank_acc.code} {bank_acc.name} (remaining: {org.currency_symbol}{max(0.0, remaining):,.2f}).",
    )
    db.session.commit()
    if remaining <= 0.01:
        flash(f"Bill {bill.bill_number} marked as paid in full.", "success")
    else:
        flash(f"Partial payment of {org.currency_symbol}{pay_amount:,.2f} recorded. Remaining balance: {org.currency_symbol}{remaining:,.2f}.", "success")
    od_warn = bank_overdraft_warning(bank_acc)
    if od_warn:
        flash(od_warn, "warning")
    return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))


@purchasing_bp.route("/bills/<uuid:bill_id>/void", methods=["POST"])
@login_required
@admin_required
def bill_void(bill_id):
    """Only a still-draft bill can be voided here -- same rule and same
    rationale as invoice_void: an approved or paid bill already has real
    journal postings, so undoing it needs a deliberate reversing entry
    from the Journal module, not a silent status flip."""
    bill = Bill.query.filter_by(id=bill_id).first_or_404()
    if bill.status != "draft":
        flash("Only a draft bill can be voided here — an approved or paid bill already has journal postings; "
              "reverse those from the Journal instead.", "error")
        return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))
    bill.status = "void"
    db.session.commit()
    flash(f"Bill {bill.bill_number} voided.", "success")
    return redirect(url_for("purchasing.bill_detail", bill_id=bill_id))


# ---------------------------------------------------------------------------
# Purchase Orders & Encumbrance Workflow Engine
# ---------------------------------------------------------------------------

def _log_po_audit(po, action, actor_id, details=""):
    """Appends a cryptographically chained SHA-256 audit entry."""
    last_entry = (
        POAuditTrail.query.filter_by(po_id=po.id)
        .order_by(POAuditTrail.timestamp.desc())
        .first()
    )
    prev_hash = last_entry.current_hash if last_entry else ("0" * 64)
    now = datetime.utcnow()
    timestamp_str = now.strftime("%Y-%m-%d %H:%M:%S")
    curr_hash = POAuditTrail.compute_hash(
        prev_hash=prev_hash,
        po_id=str(po.id),
        actor_id=str(actor_id) if actor_id else "",
        action=action,
        timestamp_str=timestamp_str,
        details=details,
    )
    audit = POAuditTrail(
        organization_id=po.organization_id,
        po_id=po.id,
        action=action,
        actor_id=actor_id,
        timestamp=now,
        details=details,
        previous_hash=prev_hash,
        current_hash=curr_hash,
    )
    db.session.add(audit)


@purchasing_bp.route("/purchase-orders")
@login_required
def purchase_orders_list():
    filter_status = request.args.get("status", "all")
    query = PurchaseOrder.query.order_by(PurchaseOrder.po_date.desc(), PurchaseOrder.po_number.desc())

    if filter_status == "pending_review":
        query = query.filter(PurchaseOrder.status.in_(["pending_finance_review", "pending_director_approval"]))
    elif filter_status in PO_STATUSES:
        query = query.filter_by(status=filter_status)

    pos = query.all()
    all_pos = PurchaseOrder.query.all()
    total_encumbered = sum(p.total for p in all_pos if p.status == "approved_committed")
    count_pending_finance = sum(1 for p in all_pos if p.status == "pending_finance_review")
    count_pending_director = sum(1 for p in all_pos if p.status == "pending_director_approval")

    return render_template(
        "purchasing/purchase_orders.html",
        pos=pos,
        filter_status=filter_status,
        total_encumbered=total_encumbered,
        count_pending_finance=count_pending_finance,
        count_pending_director=count_pending_director,
        status_labels=PO_STATUS_LABELS,
    )


@purchasing_bp.route("/purchase-orders/new", methods=["GET", "POST"])
@login_required
def po_new():
    vendors = Vendor.query.filter_by(active=True).order_by(Vendor.name).all()
    projects = Project.query.filter_by(active=True).order_by(Project.name).all()
    expense_accounts = _expense_accounts()

    if not vendors:
        flash("Add at least one active vendor before creating a purchase order.", "error")
        return redirect(url_for("purchasing.vendors_list"))
    if not projects and not current_user.organization.is_sme:
        flash("Add at least one active project/grant before creating a purchase order.", "error")
        return redirect(url_for("accounting.projects"))

    if request.method == "POST":
        vendor_id_raw = request.form.get("vendor_id")
        project_id_raw = request.form.get("project_id")
        try:
            vendor_id = uuid.UUID(vendor_id_raw) if vendor_id_raw else None
            project_id = uuid.UUID(project_id_raw) if project_id_raw else None
        except (ValueError, AttributeError):
            vendor_id = None
            project_id = None

        po_date_raw = request.form.get("po_date")
        po_date = datetime.strptime(po_date_raw, "%Y-%m-%d").date() if po_date_raw else date.today()
        del_date_raw = request.form.get("delivery_date") or None
        delivery_date = datetime.strptime(del_date_raw, "%Y-%m-%d").date() if del_date_raw else None
        reference = request.form.get("reference", "").strip()
        notes = request.form.get("notes", "").strip()
        submit_action = request.form.get("action", "draft")  # 'draft' or 'submit'

        descriptions = request.form.getlist("description[]")
        account_ids = request.form.getlist("account_id[]")
        quantities = request.form.getlist("quantity[]")
        units = request.form.getlist("unit[]")
        unit_prices = request.form.getlist("unit_price[]")
        amounts = request.form.getlist("amount[]")

        lines = []
        total_amount = 0.0
        n_rows = max(len(descriptions), len(account_ids), len(amounts))
        for idx in range(n_rows):
            desc = descriptions[idx] if idx < len(descriptions) else ""
            acct_id = account_ids[idx] if idx < len(account_ids) else ""
            qty_raw = quantities[idx] if idx < len(quantities) else "1"
            unit_raw = units[idx] if idx < len(units) else ""
            up_raw = unit_prices[idx] if idx < len(unit_prices) else ""
            amt = amounts[idx] if idx < len(amounts) else ""

            if not acct_id:
                continue
            try:
                acct_uuid = uuid.UUID(acct_id)
            except (ValueError, AttributeError):
                continue
            try:
                qty_val = float(qty_raw) if qty_raw not in (None, "") else 1.0
                if qty_val <= 0:
                    qty_val = 1.0
            except ValueError:
                qty_val = 1.0
            try:
                up_val = float(up_raw) if up_raw not in (None, "") else None
            except ValueError:
                up_val = None
            try:
                amt_val = float(amt or 0)
            except ValueError:
                amt_val = 0.0
            if amt_val <= 0 and up_val and up_val > 0:
                amt_val = round(qty_val * up_val, 2)
            if amt_val <= 0:
                continue
            total_amount += amt_val
            lines.append(POLine(
                organization_id=current_user.organization_id,
                account_id=acct_uuid,
                description=desc.strip(),
                quantity=qty_val,
                unit=unit_raw.strip()[:40] or None,
                unit_price=up_val,
                amount=amt_val,
            ))

        project = Project.query.filter_by(id=project_id).first() if project_id else None
        is_sme = current_user.organization.is_sme
        if not vendor_id:
            flash("Please choose a vendor.", "error")
        elif not project and not is_sme:
            flash("Please select a valid project / grant.", "error")
        elif not lines:
            flash("Add at least one item line with category and amount.", "error")
        elif project and submit_action == "submit" and (project.budget or 0) > 0 and total_amount > project.available_budget:
            sym = current_user.organization.currency_symbol
            flash(
                f"Budget check failed! Project '{project.name}' has available budget of {sym}{project.available_budget:,.2f}. "
                f"Requested PO amount is {sym}{total_amount:,.2f} (Deficit: {sym}{total_amount - project.available_budget:,.2f}).",
                "error",
            )
        else:
            # Also verify per-account budget lines when submitting against a project
            line_budget_error = None
            if project and submit_action == "submit":
                from collections import defaultdict
                acct_totals = defaultdict(float)
                for l in lines:
                    acct_totals[l.account_id] += l.amount
                for acct_id, amt in acct_totals.items():
                    b_ok, _, _, b_msg = validate_project_budget(project, acct_id, round(amt, 2))
                    if not b_ok:
                        line_budget_error = b_msg
                        break
            if line_budget_error:
                flash(f"Blocked (Requirement C-02): {line_budget_error}", "error")
            else:
                status = "pending_finance_review" if submit_action == "submit" else "draft"
                po = PurchaseOrder(
                    organization_id=current_user.organization_id,
                    po_number=next_po_number(current_user.organization_id),
                    vendor_id=vendor_id,
                    project_id=project.id if project else None,
                    po_date=po_date,
                    delivery_date=delivery_date,
                    reference=reference,
                    notes=notes,
                    amount=round(total_amount, 2),
                    status=status,
                    preparer_id=current_user.id,
                    submitted_at=datetime.utcnow() if submit_action == "submit" else None,
                    lines=lines,
                )
                db.session.add(po)
                db.session.flush()

                # Record cryptographic audit entry
                sym = current_user.organization.currency_symbol
                action_name = "SUBMITTED_FOR_REVIEW" if submit_action == "submit" else "PREPARED_DRAFT"
                proj_label = f" against {project.name}" if project else ""
                action_desc = (
                    f"Created and submitted PO for {sym}{total_amount:,.2f}{proj_label}"
                    if submit_action == "submit"
                    else f"Saved draft PO for {sym}{total_amount:,.2f}"
                )
                _log_po_audit(po, action=action_name, actor_id=current_user.id, details=action_desc)
                record_audit(
                    "Purchasing", "po_created",
                    entity_type="PurchaseOrder", entity_id=po.id, entity_label=po.po_number,
                    details=action_desc,
                )

                db.session.commit()
                if submit_action == "submit":
                    flash(f"Purchase Order {po.po_number} submitted for Finance Review.", "success")
                else:
                    flash(f"Draft Purchase Order {po.po_number} created.", "success")
                return redirect(url_for("purchasing.po_detail", po_id=po.id))

    catalog_items = CatalogItem.query.filter_by(active=True).order_by(CatalogItem.name).all()
    return render_template(
        "purchasing/po_form.html",
        vendors=vendors,
        projects=projects,
        expense_accounts=expense_accounts,
        catalog_items=catalog_items,
        today=date.today().isoformat(),
    )


@purchasing_bp.route("/purchase-orders/<uuid:po_id>")
@login_required
def po_detail(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id).first_or_404()
    project_summary = po.project.get_budget_summary() if po.project else None
    audit_valid, audit_msg = po.verify_audit_trail()

    can_submit = po.status == "draft" and (current_user.id == po.preparer_id or current_user.is_admin)
    can_finance_review = (
        po.status == "pending_finance_review"
        and current_user.is_finance_manager
        and current_user.id != po.preparer_id
    )
    can_director_approve = (
        po.status == "pending_director_approval"
        and current_user.is_director
        and current_user.id != po.preparer_id
    )
    can_reject = (
        po.status in ["pending_finance_review", "pending_director_approval"]
        and (current_user.is_finance_manager or current_user.is_director)
        and current_user.id != po.preparer_id
    )
    can_fulfill = po.status == "approved_committed" and (current_user.is_admin or current_user.is_finance_manager)
    can_cancel = po.status in ["draft", "pending_finance_review", "pending_director_approval", "approved_committed"] and current_user.is_admin

    return render_template(
        "purchasing/po_detail.html",
        po=po,
        project_summary=project_summary,
        audit_valid=audit_valid,
        audit_msg=audit_msg,
        can_submit=can_submit,
        can_finance_review=can_finance_review,
        can_director_approve=can_director_approve,
        can_reject=can_reject,
        can_fulfill=can_fulfill,
        can_cancel=can_cancel,
    )


@purchasing_bp.route("/purchase-orders/<uuid:po_id>/submit", methods=["POST"])
@login_required
def po_submit(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id).first_or_404()
    if po.status != "draft":
        flash("Only draft purchase orders can be submitted.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    sym = current_user.organization.currency_symbol
    if po.project and (po.project.budget or 0) > 0 and po.total > po.project.available_budget:
        flash(
            f"Budget Check Failed: Project '{po.project.name}' available budget is {sym}{po.project.available_budget:,.2f}. "
            f"This PO requires {sym}{po.total:,.2f}.",
            "error",
        )
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    po.status = "pending_finance_review"
    po.preparer_id = current_user.id
    po.submitted_at = datetime.utcnow()
    _log_po_audit(
        po,
        action="SUBMITTED_FOR_REVIEW",
        actor_id=current_user.id,
        details=f"Submitted PO for {sym}{po.total:,.2f} for Finance Review.",
    )
    db.session.commit()
    flash(f"Purchase Order {po.po_number} submitted for Finance Review.", "success")
    return redirect(url_for("purchasing.po_detail", po_id=po.id))


@purchasing_bp.route("/purchase-orders/<uuid:po_id>/finance-review", methods=["POST"])
@login_required
def po_finance_review(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id).first_or_404()
    if po.status != "pending_finance_review":
        flash("This purchase order is not pending Finance review.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    if not current_user.is_finance_manager:
        flash("Only a Finance Manager or Administrator can review purchase orders.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    # Strict Segregation of Duties: Preparer cannot review/approve their own PO
    if po.preparer_id == current_user.id:
        flash("Segregation of Duties Violation: You prepared this purchase order. A different Finance Manager or Director must review it.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    sym = current_user.organization.currency_symbol
    # Pre-spend budget verification
    if po.project and (po.project.budget or 0) > 0 and po.total > po.project.available_budget:
        flash(f"Budget Exceeded! Project '{po.project.name}' has available budget of {sym}{po.project.available_budget:,.2f}.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    user_limit = current_user.approval_limit or 0.0
    po.reviewer_id = current_user.id
    po.reviewed_at = datetime.utcnow()

    # If within limit (or user is director/admin): approve directly and encumber funds
    if current_user.can_approve(po.total):
        po.status = "approved_committed"
        po.approver_id = current_user.id
        po.approved_at = datetime.utcnow()
        _log_po_audit(
            po,
            action="FINANCE_APPROVED_COMMITTED",
            actor_id=current_user.id,
            details=f"Approved under delegated financial authority (Limit: {sym}{user_limit:,.2f}). Funds reserved.",
        )
        record_audit(
            "Purchasing", "po_approved",
            entity_type="PurchaseOrder", entity_id=po.id, entity_label=po.po_number,
            details=f"Approved PO {po.po_number} ({sym}{po.total:,.2f}).",
        )
        proj_note = f" encumbered against {po.project.name}" if po.project else ""
        flash(f"Purchase Order {po.po_number} approved! {sym}{po.total:,.2f}{proj_note}.", "success")
    else:
        # Exceeds limit: escalate to Director
        po.status = "pending_director_approval"
        _log_po_audit(
            po,
            action="ESCALATED_TO_DIRECTOR",
            actor_id=current_user.id,
            details=f"PO amount {sym}{po.total:,.2f} exceeds Finance Manager limit {sym}{user_limit:,.2f}. Escalated to Director.",
        )
        flash(
            f"Reviewed. PO {po.po_number} amount ({sym}{po.total:,.2f}) exceeds your delegated limit ({sym}{user_limit:,.2f}). "
            "Escalated to Director for Executive Approval.",
            "info",
        )

    db.session.commit()
    return redirect(url_for("purchasing.po_detail", po_id=po.id))


@purchasing_bp.route("/purchase-orders/<uuid:po_id>/director-approve", methods=["POST"])
@login_required
def po_director_approve(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id).first_or_404()
    if po.status != "pending_director_approval":
        flash("This purchase order is not pending Director approval.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    if not current_user.is_director:
        flash("Only a Director or Executive Approver can grant executive approval.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    # Strict Segregation of Duties: Preparer cannot approve their own PO
    if po.preparer_id == current_user.id:
        flash("Segregation of Duties Violation: You prepared this purchase order and cannot approve it.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    sym = current_user.organization.currency_symbol
    if po.project and (po.project.budget or 0) > 0 and po.total > po.project.available_budget:
        flash(f"Budget Exceeded! Project '{po.project.name}' has available budget of {sym}{po.project.available_budget:,.2f}.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    po.status = "approved_committed"
    po.approver_id = current_user.id
    po.approved_at = datetime.utcnow()
    proj_note = f" to project {po.project.name}" if po.project else ""
    _log_po_audit(
        po,
        action="DIRECTOR_EXECUTIVE_APPROVED",
        actor_id=current_user.id,
        details=f"Executive approval granted. {sym}{po.total:,.2f} committed{proj_note}.",
    )
    record_audit(
        "Purchasing", "po_director_approved",
        entity_type="PurchaseOrder", entity_id=po.id, entity_label=po.po_number,
        details=f"Director executive approval granted for PO {po.po_number} ({sym}{po.total:,.2f}).",
    )
    db.session.commit()
    flash(f"Purchase Order {po.po_number} granted Executive Approval! Funds reserved.", "success")
    return redirect(url_for("purchasing.po_detail", po_id=po.id))


@purchasing_bp.route("/purchase-orders/<uuid:po_id>/reject", methods=["POST"])
@login_required
def po_reject(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id).first_or_404()
    if po.status not in ["pending_finance_review", "pending_director_approval"]:
        flash("Only pending purchase orders can be rejected.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    if not (current_user.is_finance_manager or current_user.is_director):
        flash("You do not have permission to reject purchase orders.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    if po.preparer_id == current_user.id:
        flash("You cannot review or reject your own purchase order.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    reason = request.form.get("reason", "").strip() or "No reason provided."
    po.status = "rejected"
    po.rejection_reason = reason
    _log_po_audit(
        po,
        action="REJECTED",
        actor_id=current_user.id,
        details=f"Rejected. Reason: {reason}",
    )
    db.session.commit()
    flash(f"Purchase Order {po.po_number} rejected.", "warning")
    return redirect(url_for("purchasing.po_detail", po_id=po.id))


@purchasing_bp.route("/purchase-orders/<uuid:po_id>/convert-to-bill", methods=["POST"])
@login_required
def po_convert_to_bill(po_id):
    """Liquidates the PO encumbrance into an actual Vendor Bill in Accounts Payable."""
    po = PurchaseOrder.query.filter_by(id=po_id).first_or_404()
    if po.status != "approved_committed":
        flash("Only approved & committed purchase orders can be converted to bills.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    bill_lines = []
    for line in po.lines:
        unit_suffix = ""
        if line.unit:
            unit_suffix = f" ({line.qty_display} {line.unit})"
        elif line.quantity and line.quantity != 1.0:
            unit_suffix = f" (Qty: {line.qty_display})"
        bill_lines.append(BillLine(
            organization_id=po.organization_id,
            account_id=line.account_id,
            description=f"PO {po.po_number}: {line.description or ''}{unit_suffix}".strip(),
            amount=line.amount,
        ))

    bill = Bill(
        organization_id=po.organization_id,
        bill_number=next_bill_number(po.organization_id),
        vendor_id=po.vendor_id,
        bill_date=date.today(),
        due_date=po.delivery_date,
        reference=f"PO: {po.po_number}" + (f" / {po.reference}" if po.reference else ""),
        notes=f"Converted from Purchase Order {po.po_number}. {po.notes or ''}".strip(),
        status="draft",
        created_by=current_user.id,
        lines=bill_lines,
    )
    db.session.add(bill)
    db.session.flush()

    po.bill_id = bill.id
    po.status = "fulfilled"
    _log_po_audit(
        po,
        action="FULFILLED_CONVERTED_TO_BILL",
        actor_id=current_user.id,
        details=f"Converted to Vendor Bill {bill.bill_number}. Commitment liquidated into Accounts Payable.",
    )
    db.session.commit()
    flash(f"Purchase Order {po.po_number} converted to Bill {bill.bill_number} (Draft).", "success")
    return redirect(url_for("purchasing.bill_detail", bill_id=bill.id))


@purchasing_bp.route("/purchase-orders/<uuid:po_id>/cancel", methods=["POST"])
@login_required
@admin_required
def po_cancel(po_id):
    po = PurchaseOrder.query.filter_by(id=po_id).first_or_404()
    if po.status == "fulfilled":
        flash("Fulfilled purchase orders cannot be cancelled.", "error")
        return redirect(url_for("purchasing.po_detail", po_id=po.id))

    was_encumbered = po.status == "approved_committed"
    po.status = "cancelled"
    _log_po_audit(
        po,
        action="CANCELLED",
        actor_id=current_user.id,
        details="Purchase order cancelled. Reserved funds released." if was_encumbered else "Purchase order cancelled.",
    )
    db.session.commit()
    flash(f"Purchase Order {po.po_number} cancelled. Reserved funds released.", "success")
    return redirect(url_for("purchasing.po_detail", po_id=po.id))


# ---------------------------------------------------------------------------
# Accounts Payable (AP) Aging Report
# ---------------------------------------------------------------------------

def _ap_aging_data(as_of):
    """Groups outstanding vendor bills into standard aging buckets as of `as_of`:
    Current, 1-30, 31-60, 61-90, 90+ days overdue."""
    bills = Bill.query.filter(Bill.status.in_(["open", "partial"]), Bill.bill_date <= as_of).all()
    by_vendor = defaultdict(lambda: {"vendor": None, "current": 0.0, "d1_30": 0.0, "d31_60": 0.0, "d61_90": 0.0, "d90_plus": 0.0, "total": 0.0, "count": 0})
    for b in bills:
        bal = b.balance_due
        if bal <= 0.005:
            continue
        due = b.due_date or b.bill_date
        days_past = (as_of - due).days
        rec = by_vendor[b.vendor_id]
        rec["vendor"] = b.vendor
        rec["count"] += 1
        if days_past <= 0:
            rec["current"] = round(rec["current"] + bal, 2)
        elif days_past <= 30:
            rec["d1_30"] = round(rec["d1_30"] + bal, 2)
        elif days_past <= 60:
            rec["d31_60"] = round(rec["d31_60"] + bal, 2)
        elif days_past <= 90:
            rec["d61_90"] = round(rec["d61_90"] + bal, 2)
        else:
            rec["d90_plus"] = round(rec["d90_plus"] + bal, 2)
        rec["total"] = round(rec["total"] + bal, 2)

    rows = sorted(by_vendor.values(), key=lambda r: r["total"], reverse=True)
    totals = {
        k: round(sum(r[k] for r in rows), 2)
        for k in ("current", "d1_30", "d31_60", "d61_90", "d90_plus", "total")
    }
    return rows, totals


@purchasing_bp.route("/reports/ap-aging")
@login_required
def report_ap_aging():
    raw = request.args.get("as_of")
    try:
        as_of = datetime.strptime(raw, "%Y-%m-%d").date() if raw else date.today()
    except ValueError:
        as_of = date.today()
    rows, totals = _ap_aging_data(as_of)
    return render_template("purchasing/report_ap_aging.html", rows=rows, totals=totals, as_of=as_of)


@purchasing_bp.route("/reports/ap-aging/export/<fmt>")
@login_required
def report_ap_aging_export(fmt):
    org = current_user.organization
    cur = org.currency_code
    raw = request.args.get("as_of")
    try:
        as_of = datetime.strptime(raw, "%Y-%m-%d").date() if raw else date.today()
    except ValueError:
        as_of = date.today()
    rows, totals = _ap_aging_data(as_of)
    headers = ["Vendor", "Open Bills", f"Current ({cur})", "1–30 Days", "31–60 Days", "61–90 Days", "90+ Days", f"Total Due ({cur})"]
    subtitle = f"Accounts Payable Aging as of {as_of.strftime('%d %b %Y')}"
    if fmt == "pdf":
        orientation = request.args.get("orientation", "").strip().lower() or "landscape"
        pdf_rows = [
            [r["vendor"].name, str(r["count"]), f"{r['current']:,.2f}", f"{r['d1_30']:,.2f}",
             f"{r['d31_60']:,.2f}", f"{r['d61_90']:,.2f}", f"{r['d90_plus']:,.2f}", f"{r['total']:,.2f}"]
            for r in rows
        ]
        pdf_tot = ["Total", str(sum(r["count"] for r in rows)), f"{totals['current']:,.2f}", f"{totals['d1_30']:,.2f}",
                   f"{totals['d31_60']:,.2f}", f"{totals['d61_90']:,.2f}", f"{totals['d90_plus']:,.2f}", f"{totals['total']:,.2f}"]
        buf = generate_report_pdf("Accounts Payable Aging", subtitle, headers, pdf_rows, pdf_tot,
                                  org_name=org.name, orientation=orientation)
        return send_file(buf, mimetype="application/pdf", as_attachment=True,
                         download_name=f"ap-aging-{as_of.isoformat()}.pdf")
    if fmt == "xlsx":
        xl_rows = [
            [r["vendor"].name, r["count"], r["current"], r["d1_30"], r["d31_60"], r["d61_90"], r["d90_plus"], r["total"]]
            for r in rows
        ]
        xl_tot = ["Total", sum(r["count"] for r in rows), totals["current"], totals["d1_30"],
                  totals["d31_60"], totals["d61_90"], totals["d90_plus"], totals["total"]]
        buf = generate_report_excel("Accounts Payable Aging", subtitle, headers, xl_rows, xl_tot,
                                    numeric_columns={2, 3, 4, 5, 6, 7}, org_name=org.name)
        return send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         as_attachment=True, download_name=f"ap-aging-{as_of.isoformat()}.xlsx")
    flash("Unknown export format.", "error")
    return redirect(url_for("purchasing.report_ap_aging"))


# ---------------------------------------------------------------------------
# Vendor Account Statements (HTML + Branded PDF)
# ---------------------------------------------------------------------------

def _parse_vendor_stmt_range():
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


def _vendor_statement_data(vendor, start, end):
    """Builds opening payable balance, chronological vendor ledger transactions in [start, end], and closing balance."""
    bills = Bill.query.filter(
        Bill.vendor_id == vendor.id,
        Bill.status.in_(["open", "partial", "paid"]),
    ).all()

    events = []
    for b in bills:
        events.append({
            "date": b.bill_date,
            "order": 0,
            "ref": b.bill_number,
            "description": f"Bill {b.bill_number}" + (f" (Ref: {b.reference})" if b.reference else ""),
            "charge": round(b.total, 2),
            "credit": 0.0,
        })
        if b.settlements:
            for s in b.settlements:
                events.append({
                    "date": s.payment_date,
                    "order": 1,
                    "ref": s.reference or b.bill_number,
                    "description": f"Payment made for {b.bill_number}",
                    "charge": 0.0,
                    "credit": round(s.amount, 2),
                })
        elif b.status == "paid":
            events.append({
                "date": b.paid_date or b.bill_date,
                "order": 1,
                "ref": b.bill_number,
                "description": f"Payment made for {b.bill_number}",
                "charge": 0.0,
                "credit": round(b.total, 2),
            })

    events.sort(key=lambda e: (e["date"], e["order"], e["ref"]))
    opening = 0.0
    txs = []
    for ev in events:
        delta = ev["charge"] - ev["credit"]
        if ev["date"] < start:
            opening = round(opening + delta, 2)
        elif ev["date"] <= end:
            prev_bal = txs[-1]["balance"] if txs else opening
            bal = round(prev_bal + delta, 2)
            txs.append({**ev, "balance": bal})

    closing = txs[-1]["balance"] if txs else opening
    total_charges = round(sum(t["charge"] for t in txs), 2)
    total_credits = round(sum(t["credit"] for t in txs), 2)
    return opening, txs, closing, total_charges, total_credits


@purchasing_bp.route("/vendors/<uuid:vendor_id>/statement")
@login_required
def vendor_statement(vendor_id):
    vendor = Vendor.query.filter_by(id=vendor_id).first_or_404()
    start, end = _parse_vendor_stmt_range()
    opening, txs, closing, total_charges, total_credits = _vendor_statement_data(vendor, start, end)
    return render_template(
        "purchasing/vendor_statement.html",
        vendor=vendor, start=start, end=end,
        opening_balance=opening, transactions=txs, closing_balance=closing,
        total_charges=total_charges, total_credits=total_credits,
    )


@purchasing_bp.route("/vendors/<uuid:vendor_id>/statement/pdf")
@login_required
def vendor_statement_pdf(vendor_id):
    vendor = Vendor.query.filter_by(id=vendor_id).first_or_404()
    start, end = _parse_vendor_stmt_range()
    opening, txs, closing, _, _ = _vendor_statement_data(vendor, start, end)
    org = current_user.organization
    buf = generate_statement_pdf(
        "vendor", vendor, start, end, opening, txs, closing,
        currency_code=org.currency_code, org_name=org.name,
    )
    safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in vendor.name)[:40]
    return send_file(buf, mimetype="application/pdf", as_attachment=True,
                     download_name=f"vendor-statement-{safe_name}-{end.isoformat()}.pdf")
