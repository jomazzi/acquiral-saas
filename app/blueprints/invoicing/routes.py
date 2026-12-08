import json
import uuid
from datetime import date, datetime, timedelta

from flask import Blueprint, render_template, request, redirect, url_for, flash, send_file
from flask_login import login_required, current_user

from app.extensions import db
from app.decorators import admin_required
from app.models.accounting import Account, JournalEntry, JournalLine
from app.models.audit import record_audit
from collections import defaultdict
from app.models.invoicing import (
    Customer, Invoice, InvoiceLine, InvoiceSettlement, next_invoice_number,
    CatalogItem, ITEM_TYPES,
    Quote, QuoteLine, QUOTE_STATUSES, next_quote_number,
    CreditNote, next_credit_note_number,
    RecurringTemplate, RECURRING_FREQUENCIES,
    DEFAULT_VAT_RATE,
)
from app.pdf.invoice_pdf import generate_invoice_pdf, generate_quote_pdf, generate_statement_pdf
from app.reports.pdf_export import generate_report_pdf
from app.reports.excel_export import generate_report_excel

invoicing_bp = Blueprint("invoicing", __name__)


def _parse_uuid(val):
    if not val:
        return None
    if isinstance(val, uuid.UUID):
        return val
    try:
        return uuid.UUID(str(val))
    except (ValueError, AttributeError, TypeError):
        return None


# ---------------------------------------------------------------------------
# Customers
# ---------------------------------------------------------------------------

@invoicing_bp.route("/customers", methods=["GET", "POST"])
@login_required
def customers_list():
    if request.method == "POST":
        name = request.form["name"].strip()
        if name and not Customer.query.filter_by(name=name).first():
            db.session.add(Customer(
                organization_id=current_user.organization_id,
                name=name, email=request.form.get("email", "").strip(),
                phone=request.form.get("phone", "").strip(),
                address=request.form.get("address", "").strip(),
                notes=request.form.get("notes", "").strip(),
            ))
            db.session.commit()
            flash("Customer added.", "success")
        else:
            flash("Enter a name; it must not already exist.", "error")
        return redirect(url_for("invoicing.customers_list"))
    customers = Customer.query.order_by(Customer.name).all()
    return render_template("invoicing/customers.html", customers=customers)


@invoicing_bp.route("/customers/<uuid:customer_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def customer_edit(customer_id):
    customer = Customer.query.filter_by(id=customer_id).first_or_404()
    if request.method == "POST":
        customer.name = request.form["name"].strip()
        customer.email = request.form.get("email", "").strip()
        customer.phone = request.form.get("phone", "").strip()
        customer.address = request.form.get("address", "").strip()
        customer.notes = request.form.get("notes", "").strip()
        customer.active = bool(request.form.get("active"))
        db.session.commit()
        flash("Customer updated.", "success")
        return redirect(url_for("invoicing.customers_list"))
    return render_template("invoicing/customer_edit.html", customer=customer)


# ---------------------------------------------------------------------------
# Invoices
# ---------------------------------------------------------------------------

@invoicing_bp.route("/invoices")
@login_required
def invoices_list():
    invoices = Invoice.query.order_by(Invoice.issue_date.desc(), Invoice.invoice_number.desc()).all()
    return render_template("invoicing/invoices.html", invoices=invoices)


@invoicing_bp.route("/invoices/new", methods=["GET", "POST"])
@login_required
def invoice_new():
    customers = Customer.query.filter_by(active=True).order_by(Customer.name).all()
    if not customers:
        flash("Add a customer before creating an invoice.", "error")
        return redirect(url_for("invoicing.customers_list"))

    if request.method == "POST":
        customer_id = _parse_uuid(request.form.get("customer_id"))
        issue_date = datetime.strptime(request.form["issue_date"], "%Y-%m-%d").date()
        due_date_raw = request.form.get("due_date") or None
        due_date = datetime.strptime(due_date_raw, "%Y-%m-%d").date() if due_date_raw else None
        vat_rate = float(request.form.get("vat_rate") or 0)
        notes = request.form.get("notes", "").strip()

        descriptions = request.form.getlist("description[]")
        quantities = request.form.getlist("quantity[]")
        unit_prices = request.form.getlist("unit_price[]")

        lines = []
        for desc, qty, price in zip(descriptions, quantities, unit_prices):
            desc = desc.strip()
            if not desc:
                continue
            qty_val = float(qty or 0)
            price_val = float(price or 0)
            if qty_val <= 0 or price_val < 0:
                continue
            lines.append(InvoiceLine(
                organization_id=current_user.organization_id,
                description=desc, quantity=qty_val, unit_price=price_val,
            ))

        if not customer_id:
            flash("Choose a customer.", "error")
        elif not lines:
            flash("Add at least one line item with a description and quantity.", "error")
        else:
            invoice = Invoice(
                organization_id=current_user.organization_id,
                invoice_number=next_invoice_number(current_user.organization_id),
                customer_id=customer_id, issue_date=issue_date, due_date=due_date,
                currency=current_user.organization.currency_code,
                vat_rate=vat_rate, notes=notes, status="draft",
                created_by=current_user.id, lines=lines,
            )
            db.session.add(invoice)
            db.session.commit()
            flash(f"Invoice {invoice.invoice_number} created as a draft.", "success")
            return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice.id))

    catalog_items = CatalogItem.query.filter_by(active=True).order_by(CatalogItem.name).all()
    return render_template("invoicing/invoice_form.html", customers=customers,
                            catalog_items=catalog_items,
                            today=date.today().isoformat(),
                            default_vat_rate=current_user.organization.default_vat_rate)


@invoicing_bp.route("/invoices/<uuid:invoice_id>")
@login_required
def invoice_detail(invoice_id):
    invoice = Invoice.query.filter_by(id=invoice_id).first_or_404()
    bank_accounts = Account.query.filter_by(is_cash_or_bank=True, active=True).order_by(Account.code).all()
    from app.models.payments import InvoicePayment
    from app.payments import service as pay_service
    pay_url, payments = None, []
    if invoice.status in ("sent", "partial", "paid"):
        pay_url = url_for("pay.public_invoice", token=pay_service.ensure_share_link(invoice).token, _external=True)
        payments = InvoicePayment.query.filter_by(invoice_id=invoice.id).order_by(InvoicePayment.created_at).all()
    return render_template("invoicing/invoice_detail.html", invoice=invoice, bank_accounts=bank_accounts,
                           pay_url=pay_url, payments=payments, today=date.today().isoformat())


@invoicing_bp.route("/invoices/<uuid:invoice_id>/pdf")
@login_required
def invoice_pdf(invoice_id):
    invoice = Invoice.query.filter_by(id=invoice_id).first_or_404()
    from app.payments import service as pay_service
    pay_url = None
    if invoice.status == "sent":
        pay_url = url_for("pay.public_invoice", token=pay_service.ensure_share_link(invoice).token, _external=True)
    pdf_buf = generate_invoice_pdf(invoice, pay_url=pay_url, org_name=current_user.organization.name)
    return send_file(pdf_buf, mimetype="application/pdf", as_attachment=True,
                      download_name=f"{invoice.invoice_number}.pdf")


@invoicing_bp.route("/invoices/<uuid:invoice_id>/send", methods=["POST"])
@login_required
def invoice_send(invoice_id):
    """Marks the invoice sent and posts it to the books: Dr Accounts
    Receivable, Cr Service/Invoice Income (+ Cr VAT Payable if a VAT
    rate applies). Deliberately separate from invoice creation -- a
    draft invoice can be edited/discarded freely with no accounting
    impact; only a sent invoice hits the general ledger."""
    invoice = Invoice.query.filter_by(id=invoice_id).first_or_404()
    if invoice.status != "draft":
        flash("Only a draft invoice can be sent.", "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))
    if not invoice.lines:
        flash("Cannot send an invoice with no line items.", "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))
    lock_err = current_user.organization.period_lock_error(invoice.issue_date)
    if lock_err:
        flash(lock_err, "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))

    ar_account = Account.query.filter_by(code="2300").first()
    income_account = Account.query.filter_by(code="4200").first()
    vat_account = Account.query.filter_by(code="2230").first()

    org_id = current_user.organization_id
    lines = [
        JournalLine(organization_id=org_id, account_id=ar_account.id, debit=invoice.total, credit=0,
                    description=f"Invoice {invoice.invoice_number} — {invoice.customer.name}"),
        JournalLine(organization_id=org_id, account_id=income_account.id, debit=0, credit=invoice.subtotal,
                    description=f"Invoice {invoice.invoice_number} — {invoice.customer.name}"),
    ]
    if invoice.vat_amount and vat_account:
        lines.append(JournalLine(organization_id=org_id, account_id=vat_account.id, debit=0, credit=invoice.vat_amount,
                                  description=f"VAT on {invoice.invoice_number}"))

    entry = JournalEntry(organization_id=org_id, entry_date=invoice.issue_date,
                          memo=f"Invoice {invoice.invoice_number} to {invoice.customer.name}",
                          reference=invoice.invoice_number, source="invoice",
                          created_by=current_user.id, lines=lines)
    db.session.add(entry)
    db.session.flush()
    invoice.sent_journal_entry_id = entry.id
    invoice.status = "sent"
    record_audit(
        "Invoicing", "invoice_sent",
        entity_type="Invoice", entity_id=invoice.id, entity_label=invoice.invoice_number,
        details=f"Sent invoice {invoice.invoice_number} to {invoice.customer.name} ({invoice.currency} {invoice.total:,.2f}).",
    )
    db.session.commit()
    flash(f"Invoice {invoice.invoice_number} sent and posted to the journal.", "success")
    return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))


@invoicing_bp.route("/invoices/<uuid:invoice_id>/record-payment", methods=["POST"])
@login_required
def invoice_record_payment(invoice_id):
    """Records a full or partial payment against an invoice:
    Posts Dr Bank/Cash, Cr Accounts Receivable (2300)."""
    invoice = Invoice.query.filter_by(id=invoice_id).first_or_404()
    if invoice.status not in ("sent", "partial") or invoice.balance_due <= 0:
        flash("Only a sent or partially paid invoice with a remaining balance can receive payment.", "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))

    bank_acc_id = _parse_uuid(request.form.get("bank_account_id"))
    bank_acc = Account.query.filter_by(id=bank_acc_id).first() if bank_acc_id else None
    if not bank_acc or not bank_acc.is_cash_or_bank:
        flash("Choose which account received the payment.", "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))

    pay_date_raw = (request.form.get("payment_date") or "").strip()
    try:
        pay_date = datetime.strptime(pay_date_raw, "%Y-%m-%d").date() if pay_date_raw else date.today()
    except ValueError:
        pay_date = date.today()

    org = current_user.organization
    lock_err = org.period_lock_error(pay_date)
    if lock_err:
        flash(lock_err, "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))

    bal_due = invoice.balance_due
    amt_raw = (request.form.get("amount") or "").strip()
    try:
        pay_amount = round(float(amt_raw), 2) if amt_raw else bal_due
    except ValueError:
        pay_amount = 0.0
    if pay_amount <= 0 or pay_amount > round(bal_due + 0.01, 2):
        flash(f"Enter a payment amount between 0.01 and the remaining balance ({org.currency_symbol}{bal_due:,.2f}).", "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))
    pay_amount = min(pay_amount, bal_due)

    rate = 1.0
    if bank_acc.currency != org.currency_code:
        rate = request.form.get("exchange_rate", type=float) or 0
        if rate <= 0:
            flash(f"Enter the {org.currency_name} exchange rate for {bank_acc.name} ({bank_acc.currency}).", "error")
            return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))

    pay_ref = (request.form.get("reference") or "").strip()[:100] or invoice.invoice_number
    pay_notes = (request.form.get("notes") or "").strip()[:300] or None

    ar_account = Account.query.filter_by(code="2300").first()
    native_amount = (pay_amount / rate) if rate else pay_amount

    org_id = current_user.organization_id
    is_partial = pay_amount < bal_due
    entry = JournalEntry(
        organization_id=org_id, entry_date=pay_date,
        memo=f"{'Partial payment' if is_partial else 'Payment'} received for {invoice.invoice_number} — {invoice.customer.name}",
        reference=pay_ref, source="invoice_payment", created_by=current_user.id,
        lines=[
            JournalLine(organization_id=org_id, account_id=bank_acc.id, debit=native_amount, credit=0,
                        exchange_rate=rate, description=f"Payment: {invoice.invoice_number}"),
            JournalLine(organization_id=org_id, account_id=ar_account.id, debit=0, credit=pay_amount,
                        description=f"Payment: {invoice.invoice_number}"),
        ],
    )
    db.session.add(entry)
    db.session.flush()

    settlement = InvoiceSettlement(
        organization_id=org_id,
        invoice_id=invoice.id,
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

    invoice.payment_journal_entry_id = entry.id
    remaining = round(bal_due - pay_amount, 2)
    if remaining <= 0.01:
        invoice.status = "paid"
        invoice.paid_date = pay_date
    else:
        invoice.status = "partial"

    record_audit(
        "Invoicing", "invoice_partial_payment" if remaining > 0.01 else "invoice_paid",
        entity_type="Invoice", entity_id=invoice.id, entity_label=invoice.invoice_number,
        details=(
            f"Recorded payment of {invoice.currency} {pay_amount:,.2f} for {invoice.invoice_number} "
            f"into {bank_acc.code} {bank_acc.name} (remaining balance: {invoice.currency} {max(0.0, remaining):,.2f})."
        ),
    )
    db.session.commit()
    if remaining <= 0.01:
        flash(f"Invoice {invoice.invoice_number} marked as paid in full.", "success")
    else:
        flash(f"Partial payment of {org.currency_symbol}{pay_amount:,.2f} recorded. Remaining balance: {org.currency_symbol}{remaining:,.2f}.", "success")
    return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))


@invoicing_bp.route("/invoices/<uuid:invoice_id>/credit-note", methods=["POST"])
@login_required
def invoice_credit_note(invoice_id):
    """Issues a Customer Credit Note against a posted invoice:
    Posts Dr 4200 Income (+ Dr 2230 VAT Payable) / Cr 2300 Accounts Receivable."""
    invoice = Invoice.query.filter_by(id=invoice_id).first_or_404()
    if invoice.status not in ("sent", "partial", "paid"):
        flash("Credit notes can only be issued against a posted (sent, partial, or paid) invoice.", "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))

    org = current_user.organization
    issue_date_raw = (request.form.get("issue_date") or "").strip()
    try:
        issue_date = datetime.strptime(issue_date_raw, "%Y-%m-%d").date() if issue_date_raw else date.today()
    except ValueError:
        issue_date = date.today()

    lock_err = org.period_lock_error(issue_date)
    if lock_err:
        flash(lock_err, "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))

    reason = (request.form.get("reason") or "").strip()[:300]
    if not reason:
        flash("Enter a reason for the credit note.", "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))

    max_creditable = round(invoice.total - invoice.credit_applied, 2)
    amt_raw = (request.form.get("amount") or "").strip()
    try:
        cn_total = round(float(amt_raw), 2) if amt_raw else invoice.balance_due
    except ValueError:
        cn_total = 0.0
    if cn_total <= 0 or cn_total > round(max_creditable + 0.01, 2):
        flash(f"Credit note amount must be between 0.01 and {org.currency_symbol}{max_creditable:,.2f}.", "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))
    cn_total = min(cn_total, max_creditable)

    vat_rate = float(invoice.vat_rate or 0.0)
    if vat_rate > 0:
        cn_subtotal = round(cn_total / (1.0 + vat_rate / 100.0), 2)
        cn_vat = round(cn_total - cn_subtotal, 2)
    else:
        cn_subtotal = cn_total
        cn_vat = 0.0

    ar_account = Account.query.filter_by(code="2300").first()
    income_account = Account.query.filter_by(code="4200").first()
    vat_account = Account.query.filter_by(code="2230").first()

    org_id = current_user.organization_id
    cn_num = next_credit_note_number(org_id)
    j_lines = [
        JournalLine(organization_id=org_id, account_id=income_account.id, debit=cn_subtotal, credit=0,
                    description=f"Credit Note {cn_num} ({invoice.invoice_number}): {reason}"),
        JournalLine(organization_id=org_id, account_id=ar_account.id, debit=0, credit=cn_total,
                    description=f"Credit Note {cn_num} — {invoice.customer.name}"),
    ]
    if cn_vat > 0 and vat_account:
        j_lines.append(JournalLine(organization_id=org_id, account_id=vat_account.id, debit=cn_vat, credit=0,
                                   description=f"VAT reversal on {cn_num}"))

    entry = JournalEntry(
        organization_id=org_id, entry_date=issue_date,
        memo=f"Credit Note {cn_num} against {invoice.invoice_number} — {invoice.customer.name}",
        reference=cn_num, source="credit_note", created_by=current_user.id, lines=j_lines,
    )
    db.session.add(entry)
    db.session.flush()

    cn = CreditNote(
        organization_id=org_id,
        credit_note_number=cn_num,
        invoice_id=invoice.id,
        customer_id=invoice.customer_id,
        issue_date=issue_date,
        reason=reason,
        currency=invoice.currency,
        subtotal=cn_subtotal,
        vat_rate=vat_rate,
        vat_amount=cn_vat,
        total=cn_total,
        status="issued",
        journal_entry_id=entry.id,
        created_by=current_user.id,
    )
    db.session.add(cn)
    db.session.flush()

    if invoice.status in ("sent", "partial"):
        new_bal = max(0.0, round(invoice.total - invoice.amount_settled - (invoice.credit_applied), 2))
        if new_bal <= 0.01:
            invoice.status = "paid"
            invoice.paid_date = issue_date
        elif invoice.amount_paid > 0:
            invoice.status = "partial"

    record_audit(
        "Invoicing", "credit_note_issued",
        entity_type="CreditNote", entity_id=cn.id, entity_label=cn_num,
        details=f"Issued Credit Note {cn_num} for {invoice.currency} {cn_total:,.2f} against {invoice.invoice_number} ({reason}).",
    )
    db.session.commit()
    flash(f"Credit Note {cn_num} issued for {org.currency_symbol}{cn_total:,.2f} and posted to the journal.", "success")
    return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))


@invoicing_bp.route("/credit-notes")
@login_required
def credit_notes_list():
    notes = CreditNote.query.order_by(CreditNote.issue_date.desc(), CreditNote.credit_note_number.desc()).all()
    return render_template("invoicing/credit_notes.html", credit_notes=notes)


# ---------------------------------------------------------------------------
# Products & Services Catalog
# ---------------------------------------------------------------------------

@invoicing_bp.route("/catalog", methods=["GET", "POST"])
@login_required
def catalog_list():
    org = current_user.organization
    income_accounts = Account.query.filter_by(type="Income", active=True).order_by(Account.code).all()
    expense_accounts = Account.query.filter(Account.type.in_(["Expense", "Asset"]), Account.active.is_(True)).order_by(Account.code).all()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        sku = request.form.get("sku", "").strip() or None
        item_type = (request.form.get("item_type") or "service").strip().lower()
        if item_type not in ITEM_TYPES:
            item_type = "service"
        description = request.form.get("description", "").strip()
        unit = request.form.get("unit", "").strip()[:40] or None
        sale_price = float(request.form.get("sale_price") or 0)
        cost_price = float(request.form.get("cost_price") or 0)
        vat_raw = (request.form.get("default_vat_rate") or "").strip()
        default_vat = float(vat_raw) if vat_raw != "" else org.default_vat_rate
        inc_id = _parse_uuid(request.form.get("income_account_id"))
        exp_id = _parse_uuid(request.form.get("expense_account_id"))

        if not name:
            flash("Item name is required.", "error")
        elif CatalogItem.query.filter_by(name=name).first():
            flash(f"A catalog item named '{name}' already exists.", "error")
        else:
            item = CatalogItem(
                organization_id=org.id, sku=sku, name=name, item_type=item_type,
                description=description, unit=unit, sale_price=sale_price, cost_price=cost_price,
                income_account_id=inc_id, expense_account_id=exp_id,
                default_vat_rate=default_vat, active=True,
            )
            db.session.add(item)
            db.session.flush()
            record_audit(
                "Invoicing", "catalog_item_created",
                entity_type="CatalogItem", entity_id=item.id, entity_label=item.name,
                details=f"Added {item_type} '{name}' (sale {sale_price:,.2f}, cost {cost_price:,.2f}).",
            )
            db.session.commit()
            flash(f"Added '{name}' to Products & Services catalog.", "success")
        return redirect(url_for("invoicing.catalog_list"))

    items = CatalogItem.query.order_by(CatalogItem.active.desc(), CatalogItem.name).all()
    return render_template(
        "invoicing/catalog.html",
        items=items,
        income_accounts=income_accounts,
        expense_accounts=expense_accounts,
        default_vat_rate=org.default_vat_rate,
    )


@invoicing_bp.route("/catalog/<uuid:item_id>/edit", methods=["GET", "POST"])
@login_required
def catalog_edit(item_id):
    item = CatalogItem.query.filter_by(id=item_id).first_or_404()
    income_accounts = Account.query.filter_by(type="Income", active=True).order_by(Account.code).all()
    expense_accounts = Account.query.filter(Account.type.in_(["Expense", "Asset"]), Account.active.is_(True)).order_by(Account.code).all()
    if request.method == "POST":
        item.name = request.form.get("name", "").strip()
        item.sku = request.form.get("sku", "").strip() or None
        item.item_type = request.form.get("item_type", "service")
        item.description = request.form.get("description", "").strip()
        item.unit = request.form.get("unit", "").strip()[:40] or None
        item.sale_price = float(request.form.get("sale_price") or 0)
        item.cost_price = float(request.form.get("cost_price") or 0)
        vat_raw = (request.form.get("default_vat_rate") or "").strip()
        item.default_vat_rate = float(vat_raw) if vat_raw != "" else None
        item.income_account_id = _parse_uuid(request.form.get("income_account_id"))
        item.expense_account_id = _parse_uuid(request.form.get("expense_account_id"))
        item.active = bool(request.form.get("active"))
        record_audit(
            "Invoicing", "catalog_item_updated",
            entity_type="CatalogItem", entity_id=item.id, entity_label=item.name,
            details=f"Updated catalog item '{item.name}'.",
        )
        db.session.commit()
        flash("Catalog item updated.", "success")
        return redirect(url_for("invoicing.catalog_list"))
    return render_template("invoicing/catalog_edit.html", item=item,
                           income_accounts=income_accounts, expense_accounts=expense_accounts)


# ---------------------------------------------------------------------------
# Quotes / Estimates -> One-Click Convert to Invoice
# ---------------------------------------------------------------------------

@invoicing_bp.route("/quotes")
@login_required
def quotes_list():
    quotes = Quote.query.order_by(Quote.quote_date.desc(), Quote.quote_number.desc()).all()
    return render_template("invoicing/quotes.html", quotes=quotes)


@invoicing_bp.route("/quotes/new", methods=["GET", "POST"])
@login_required
def quote_new():
    customers = Customer.query.filter_by(active=True).order_by(Customer.name).all()
    if not customers:
        flash("Add a customer before creating a quote.", "error")
        return redirect(url_for("invoicing.customers_list"))

    if request.method == "POST":
        customer_id = _parse_uuid(request.form.get("customer_id"))
        quote_date = datetime.strptime(request.form["quote_date"], "%Y-%m-%d").date()
        valid_raw = request.form.get("valid_until") or None
        valid_until = datetime.strptime(valid_raw, "%Y-%m-%d").date() if valid_raw else None
        vat_rate = float(request.form.get("vat_rate") or 0)
        notes = request.form.get("notes", "").strip()

        descriptions = request.form.getlist("description[]")
        units = request.form.getlist("unit[]")
        quantities = request.form.getlist("quantity[]")
        unit_prices = request.form.getlist("unit_price[]")

        lines = []
        for idx, (desc, qty, price) in enumerate(zip(descriptions, quantities, unit_prices)):
            desc = desc.strip()
            if not desc:
                continue
            qty_val = float(qty or 0)
            price_val = float(price or 0)
            if qty_val <= 0 or price_val < 0:
                continue
            unit_val = (units[idx].strip()[:40] if idx < len(units) else "") or None
            lines.append(QuoteLine(
                organization_id=current_user.organization_id,
                description=desc, unit=unit_val, quantity=qty_val, unit_price=price_val,
            ))

        if not customer_id:
            flash("Choose a customer.", "error")
        elif not lines:
            flash("Add at least one line item.", "error")
        else:
            q = Quote(
                organization_id=current_user.organization_id,
                quote_number=next_quote_number(current_user.organization_id),
                customer_id=customer_id, quote_date=quote_date, valid_until=valid_until,
                currency=current_user.organization.currency_code,
                vat_rate=vat_rate, notes=notes, status="draft",
                created_by=current_user.id, lines=lines,
            )
            db.session.add(q)
            db.session.flush()
            record_audit(
                "Invoicing", "quote_created",
                entity_type="Quote", entity_id=q.id, entity_label=q.quote_number,
                details=f"Created quote {q.quote_number} ({q.currency} {q.total:,.2f}).",
            )
            db.session.commit()
            flash(f"Quote {q.quote_number} created.", "success")
            return redirect(url_for("invoicing.quote_detail", quote_id=q.id))

    catalog_items = CatalogItem.query.filter_by(active=True).order_by(CatalogItem.name).all()
    return render_template("invoicing/quote_form.html", customers=customers, catalog_items=catalog_items,
                           today=date.today().isoformat(),
                           default_vat_rate=current_user.organization.default_vat_rate)


@invoicing_bp.route("/quotes/<uuid:quote_id>")
@login_required
def quote_detail(quote_id):
    q = Quote.query.filter_by(id=quote_id).first_or_404()
    return render_template("invoicing/quote_detail.html", quote=q)


@invoicing_bp.route("/quotes/<uuid:quote_id>/pdf")
@login_required
def quote_pdf(quote_id):
    q = Quote.query.filter_by(id=quote_id).first_or_404()
    pdf_buf = generate_quote_pdf(q, org_name=current_user.organization.name)
    return send_file(pdf_buf, mimetype="application/pdf", as_attachment=True,
                     download_name=f"{q.quote_number}.pdf")


@invoicing_bp.route("/quotes/<uuid:quote_id>/status/<new_status>", methods=["POST"])
@login_required
def quote_status(quote_id, new_status):
    q = Quote.query.filter_by(id=quote_id).first_or_404()
    if new_status not in ("sent", "accepted", "declined"):
        flash("Invalid quote status.", "error")
        return redirect(url_for("invoicing.quote_detail", quote_id=quote_id))
    if q.status == "invoiced":
        flash("This quote has already been converted to an invoice.", "error")
        return redirect(url_for("invoicing.quote_detail", quote_id=quote_id))
    q.status = new_status
    record_audit(
        "Invoicing", f"quote_{new_status}",
        entity_type="Quote", entity_id=q.id, entity_label=q.quote_number,
        details=f"Marked quote {q.quote_number} as {new_status}.",
    )
    db.session.commit()
    flash(f"Quote {q.quote_number} marked as {new_status}.", "success")
    return redirect(url_for("invoicing.quote_detail", quote_id=quote_id))


@invoicing_bp.route("/quotes/<uuid:quote_id>/convert", methods=["POST"])
@login_required
def quote_convert_to_invoice(quote_id):
    """One-click convert an approved/sent/draft Quote into a draft Invoice."""
    q = Quote.query.filter_by(id=quote_id).first_or_404()
    if q.status == "invoiced" and q.converted_invoice_id:
        flash("This quote was already converted to an invoice.", "info")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=q.converted_invoice_id))
    if q.status == "declined":
        flash("Cannot convert a declined quote to an invoice.", "error")
        return redirect(url_for("invoicing.quote_detail", quote_id=quote_id))

    inv_lines = [
        InvoiceLine(
            organization_id=q.organization_id,
            description=(f"{l.description} ({l.unit})" if l.unit else l.description),
            quantity=l.quantity,
            unit_price=l.unit_price,
        )
        for l in q.lines
    ]
    inv = Invoice(
        organization_id=q.organization_id,
        invoice_number=next_invoice_number(q.organization_id),
        customer_id=q.customer_id,
        issue_date=date.today(),
        due_date=q.valid_until if (q.valid_until and q.valid_until >= date.today()) else None,
        currency=q.currency,
        vat_rate=q.vat_rate,
        notes=f"Converted from Quote {q.quote_number}. {q.notes or ''}".strip(),
        status="draft",
        created_by=current_user.id,
        lines=inv_lines,
    )
    db.session.add(inv)
    db.session.flush()
    q.status = "invoiced"
    q.converted_invoice_id = inv.id
    record_audit(
        "Invoicing", "quote_converted_to_invoice",
        entity_type="Quote", entity_id=q.id, entity_label=q.quote_number,
        details=f"Converted quote {q.quote_number} to Invoice {inv.invoice_number} ({inv.currency} {inv.total:,.2f}).",
    )
    db.session.commit()
    flash(f"Quote {q.quote_number} converted to Invoice {inv.invoice_number} (Draft).", "success")
    return redirect(url_for("invoicing.invoice_detail", invoice_id=inv.id))


# ---------------------------------------------------------------------------
# Accounts Receivable (AR) Aging Report
# ---------------------------------------------------------------------------

def _ar_aging_data(as_of):
    """Groups outstanding customer invoices into standard aging buckets as of `as_of`:
    Current, 1-30, 31-60, 61-90, 90+ days overdue."""
    invs = Invoice.query.filter(Invoice.status.in_(["sent", "partial"]), Invoice.issue_date <= as_of).all()
    by_customer = defaultdict(lambda: {"customer": None, "current": 0.0, "d1_30": 0.0, "d31_60": 0.0, "d61_90": 0.0, "d90_plus": 0.0, "total": 0.0, "count": 0})
    for inv in invs:
        bal = inv.balance_due
        if bal <= 0.005:
            continue
        due = inv.due_date or inv.issue_date
        days_past = (as_of - due).days
        rec = by_customer[inv.customer_id]
        rec["customer"] = inv.customer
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

    rows = sorted(by_customer.values(), key=lambda r: r["total"], reverse=True)
    totals = {
        k: round(sum(r[k] for r in rows), 2)
        for k in ("current", "d1_30", "d31_60", "d61_90", "d90_plus", "total")
    }
    return rows, totals


@invoicing_bp.route("/reports/ar-aging")
@login_required
def report_ar_aging():
    raw = request.args.get("as_of")
    try:
        as_of = datetime.strptime(raw, "%Y-%m-%d").date() if raw else date.today()
    except ValueError:
        as_of = date.today()
    rows, totals = _ar_aging_data(as_of)
    return render_template("invoicing/report_ar_aging.html", rows=rows, totals=totals, as_of=as_of)


@invoicing_bp.route("/reports/ar-aging/export/<fmt>")
@login_required
def report_ar_aging_export(fmt):
    org = current_user.organization
    cur = org.currency_code
    raw = request.args.get("as_of")
    try:
        as_of = datetime.strptime(raw, "%Y-%m-%d").date() if raw else date.today()
    except ValueError:
        as_of = date.today()
    rows, totals = _ar_aging_data(as_of)
    headers = ["Customer", "Open Invoices", f"Current ({cur})", "1–30 Days", "31–60 Days", "61–90 Days", "90+ Days", f"Total Due ({cur})"]
    subtitle = f"Accounts Receivable Aging as of {as_of.strftime('%d %b %Y')}"
    if fmt == "pdf":
        orientation = request.args.get("orientation", "").strip().lower() or "landscape"
        pdf_rows = [
            [r["customer"].name, str(r["count"]), f"{r['current']:,.2f}", f"{r['d1_30']:,.2f}",
             f"{r['d31_60']:,.2f}", f"{r['d61_90']:,.2f}", f"{r['d90_plus']:,.2f}", f"{r['total']:,.2f}"]
            for r in rows
        ]
        pdf_tot = ["Total", str(sum(r["count"] for r in rows)), f"{totals['current']:,.2f}", f"{totals['d1_30']:,.2f}",
                   f"{totals['d31_60']:,.2f}", f"{totals['d61_90']:,.2f}", f"{totals['d90_plus']:,.2f}", f"{totals['total']:,.2f}"]
        buf = generate_report_pdf("Accounts Receivable Aging", subtitle, headers, pdf_rows, pdf_tot,
                                  org_name=org.name, orientation=orientation)
        return send_file(buf, mimetype="application/pdf", as_attachment=True,
                         download_name=f"ar-aging-{as_of.isoformat()}.pdf")
    if fmt == "xlsx":
        xl_rows = [
            [r["customer"].name, r["count"], r["current"], r["d1_30"], r["d31_60"], r["d61_90"], r["d90_plus"], r["total"]]
            for r in rows
        ]
        xl_tot = ["Total", sum(r["count"] for r in rows), totals["current"], totals["d1_30"],
                  totals["d31_60"], totals["d61_90"], totals["d90_plus"], totals["total"]]
        buf = generate_report_excel("Accounts Receivable Aging", subtitle, headers, xl_rows, xl_tot,
                                    numeric_columns={2, 3, 4, 5, 6, 7}, org_name=org.name)
        return send_file(buf, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         as_attachment=True, download_name=f"ar-aging-{as_of.isoformat()}.xlsx")
    flash("Unknown export format.", "error")
    return redirect(url_for("invoicing.report_ar_aging"))


@invoicing_bp.route("/invoices/<uuid:invoice_id>/void", methods=["POST"])
@login_required
@admin_required
def invoice_void(invoice_id):
    """Only a still-draft invoice can be voided here -- it has no
    journal postings yet, so there's nothing to reverse. A sent or paid
    invoice already has real accounting entries; undoing those needs a
    deliberate reversing journal entry, not a status flip, so that's
    left to the Journal module rather than silently orphaning postings."""
    invoice = Invoice.query.filter_by(id=invoice_id).first_or_404()
    if invoice.status != "draft":
        flash("Only a draft invoice can be voided here — a sent or paid invoice already has journal postings; "
              "reverse those from the Journal instead.", "error")
        return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))
    invoice.status = "void"
    db.session.commit()
    flash(f"Invoice {invoice.invoice_number} voided.", "success")
    return redirect(url_for("invoicing.invoice_detail", invoice_id=invoice_id))


# ---------------------------------------------------------------------------
# Customer Account Statements (HTML + Branded PDF)
# ---------------------------------------------------------------------------

def _parse_stmt_range():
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


def _customer_statement_data(customer, start, end):
    """Builds opening balance, chronological ledger transactions in [start, end], and closing balance."""
    invs = Invoice.query.filter(
        Invoice.customer_id == customer.id,
        Invoice.status.in_(["sent", "partial", "paid"]),
    ).all()
    cns = CreditNote.query.filter_by(customer_id=customer.id).all()

    events = []
    for inv in invs:
        events.append({
            "date": inv.issue_date,
            "order": 0,
            "ref": inv.invoice_number,
            "description": f"Invoice {inv.invoice_number}" + (f" (Due {inv.due_date})" if inv.due_date else ""),
            "charge": round(inv.total, 2),
            "credit": 0.0,
        })
        if inv.settlements:
            for s in inv.settlements:
                events.append({
                    "date": s.payment_date,
                    "order": 2,
                    "ref": s.reference or inv.invoice_number,
                    "description": f"Payment received for {inv.invoice_number}",
                    "charge": 0.0,
                    "credit": round(s.amount, 2),
                })
        elif inv.status == "paid":
            events.append({
                "date": inv.paid_date or inv.issue_date,
                "order": 2,
                "ref": inv.invoice_number,
                "description": f"Payment received for {inv.invoice_number}",
                "charge": 0.0,
                "credit": round(inv.total, 2),
            })

    for cn in cns:
        events.append({
            "date": cn.issue_date,
            "order": 1,
            "ref": cn.credit_note_number,
            "description": f"Credit Note {cn.credit_note_number} ({cn.reason})",
            "charge": 0.0,
            "credit": round(cn.total, 2),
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


@invoicing_bp.route("/customers/<uuid:customer_id>/statement")
@login_required
def customer_statement(customer_id):
    customer = Customer.query.filter_by(id=customer_id).first_or_404()
    start, end = _parse_stmt_range()
    opening, txs, closing, total_charges, total_credits = _customer_statement_data(customer, start, end)
    return render_template(
        "invoicing/customer_statement.html",
        customer=customer, start=start, end=end,
        opening_balance=opening, transactions=txs, closing_balance=closing,
        total_charges=total_charges, total_credits=total_credits,
    )


@invoicing_bp.route("/customers/<uuid:customer_id>/statement/pdf")
@login_required
def customer_statement_pdf(customer_id):
    customer = Customer.query.filter_by(id=customer_id).first_or_404()
    start, end = _parse_stmt_range()
    opening, txs, closing, _, _ = _customer_statement_data(customer, start, end)
    org = current_user.organization
    buf = generate_statement_pdf(
        "customer", customer, start, end, opening, txs, closing,
        currency_code=org.currency_code, org_name=org.name,
    )
    safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in customer.name)[:40]
    return send_file(buf, mimetype="application/pdf", as_attachment=True,
                     download_name=f"statement-{safe_name}-{end.isoformat()}.pdf")


# ---------------------------------------------------------------------------
# Recurring Invoices & Recurring Bills
# ---------------------------------------------------------------------------

def _execute_recurring_template(tpl, user):
    """Generates one Invoice or Vendor Bill from `tpl`, advances next_run_date, and returns (doc_type, doc_number, doc_id)."""
    from app.models.purchasing import Bill, BillLine, next_bill_number

    org = user.organization
    org_id = org.id
    run_date = tpl.next_run_date or date.today()
    due_date = run_date + timedelta(days=int(tpl.due_days or 0)) if (tpl.due_days or 0) > 0 else run_date
    raw_lines = tpl.parsed_lines

    if tpl.template_type == "bill":
        bill_lines = []
        for l in raw_lines:
            acct_uuid = _parse_uuid(l.get("account_id"))
            amt = round(float(l.get("amount") or 0), 2)
            if acct_uuid and amt > 0:
                bill_lines.append(BillLine(
                    organization_id=org_id,
                    account_id=acct_uuid,
                    description=(l.get("description") or "").strip(),
                    amount=amt,
                ))
        if not bill_lines:
            raise ValueError("Recurring bill template has no valid line items.")

        bill = Bill(
            organization_id=org_id,
            bill_number=next_bill_number(org_id),
            vendor_id=tpl.vendor_id,
            bill_date=run_date,
            due_date=due_date,
            reference=f"REC: {tpl.name[:60]}",
            notes=tpl.notes or f"Generated from recurring schedule '{tpl.name}'.",
            status="draft",
            created_by=user.id,
            lines=bill_lines,
        )
        db.session.add(bill)
        db.session.flush()

        if tpl.auto_post and not org.period_lock_error(run_date):
            ap_account = Account.query.filter_by(code="2000").first()
            if ap_account:
                j_lines = [
                    JournalLine(organization_id=org_id, account_id=bl.account_id, debit=bl.amount, credit=0,
                                description=f"Bill {bill.bill_number} — {bill.vendor.name}: {bl.description or bl.account.name}")
                    for bl in bill.lines
                ]
                j_lines.append(JournalLine(
                    organization_id=org_id, account_id=ap_account.id, debit=0, credit=bill.total,
                    description=f"Bill {bill.bill_number} — {bill.vendor.name}",
                ))
                entry = JournalEntry(
                    organization_id=org_id, entry_date=run_date,
                    memo=f"Recurring Bill {bill.bill_number} from {bill.vendor.name}",
                    reference=bill.bill_number, source="bill", created_by=user.id, lines=j_lines,
                )
                db.session.add(entry)
                db.session.flush()
                bill.approved_journal_entry_id = entry.id
                bill.status = "open"

        tpl.runs_count = (tpl.runs_count or 0) + 1
        tpl.last_run_at = datetime.utcnow()
        tpl.advance_next_date()
        record_audit(
            "Purchasing", "recurring_bill_generated",
            entity_type="Bill", entity_id=bill.id, entity_label=bill.bill_number,
            details=f"Generated recurring bill {bill.bill_number} ({bill.status}) from '{tpl.name}' ({org.currency_symbol}{bill.total:,.2f}).",
        )
        return "bill", bill.bill_number, bill.id

    # Default: Recurring Invoice
    inv_lines = []
    for l in raw_lines:
        desc = (l.get("description") or "").strip()
        qty = float(l.get("quantity") or 0)
        price = float(l.get("unit_price") or 0)
        if desc and qty > 0 and price >= 0:
            inv_lines.append(InvoiceLine(
                organization_id=org_id,
                description=desc,
                quantity=qty,
                unit_price=price,
            ))
    if not inv_lines:
        raise ValueError("Recurring invoice template has no valid line items.")

    inv = Invoice(
        organization_id=org_id,
        invoice_number=next_invoice_number(org_id),
        customer_id=tpl.customer_id,
        issue_date=run_date,
        due_date=due_date,
        currency=org.currency_code,
        vat_rate=float(tpl.vat_rate or 0.0),
        notes=tpl.notes or f"Generated from recurring schedule '{tpl.name}'.",
        status="draft",
        created_by=user.id,
        lines=inv_lines,
    )
    db.session.add(inv)
    db.session.flush()

    if tpl.auto_post and not org.period_lock_error(run_date):
        ar_account = Account.query.filter_by(code="2300").first()
        income_account = Account.query.filter_by(code="4200").first()
        vat_account = Account.query.filter_by(code="2230").first()
        if ar_account and income_account:
            j_lines = [
                JournalLine(organization_id=org_id, account_id=ar_account.id, debit=inv.total, credit=0,
                            description=f"Invoice {inv.invoice_number} — {inv.customer.name}"),
                JournalLine(organization_id=org_id, account_id=income_account.id, debit=0, credit=inv.subtotal,
                            description=f"Invoice {inv.invoice_number}"),
            ]
            if inv.vat_amount > 0 and vat_account:
                j_lines.append(JournalLine(
                    organization_id=org_id, account_id=vat_account.id, debit=0, credit=inv.vat_amount,
                    description=f"VAT on {inv.invoice_number}",
                ))
            entry = JournalEntry(
                organization_id=org_id, entry_date=run_date,
                memo=f"Recurring Invoice {inv.invoice_number} to {inv.customer.name}",
                reference=inv.invoice_number, source="invoice", created_by=user.id, lines=j_lines,
            )
            db.session.add(entry)
            db.session.flush()
            inv.sent_journal_entry_id = entry.id
            inv.status = "sent"

    tpl.runs_count = (tpl.runs_count or 0) + 1
    tpl.last_run_at = datetime.utcnow()
    tpl.advance_next_date()
    record_audit(
        "Invoicing", "recurring_invoice_generated",
        entity_type="Invoice", entity_id=inv.id, entity_label=inv.invoice_number,
        details=f"Generated recurring invoice {inv.invoice_number} ({inv.status}) from '{tpl.name}' ({inv.currency} {inv.total:,.2f}).",
    )
    return "invoice", inv.invoice_number, inv.id


@invoicing_bp.route("/recurring")
@login_required
def recurring_list():
    templates = RecurringTemplate.query.order_by(RecurringTemplate.active.desc(), RecurringTemplate.next_run_date.asc()).all()
    due_count = sum(1 for t in templates if t.is_due)
    return render_template("invoicing/recurring.html", templates=templates, due_count=due_count)


@invoicing_bp.route("/recurring/new", methods=["GET", "POST"])
@login_required
def recurring_new():
    from app.models.purchasing import Vendor

    customers = Customer.query.filter_by(active=True).order_by(Customer.name).all()
    vendors = Vendor.query.filter_by(active=True).order_by(Vendor.name).all()
    expense_accounts = (
        Account.query
        .filter(Account.type.in_(["Expense", "Asset"]), Account.active.is_(True), Account.is_cash_or_bank.is_(False))
        .order_by(Account.code).all()
    )
    catalog_items = CatalogItem.query.filter_by(active=True).order_by(CatalogItem.name).all()
    org = current_user.organization

    if request.method == "POST":
        tpl_type = request.form.get("template_type", "invoice")
        if tpl_type not in ("invoice", "bill"):
            tpl_type = "invoice"
        name = (request.form.get("name") or "").strip()[:150]
        freq = request.form.get("frequency", "monthly")
        if freq not in RECURRING_FREQUENCIES:
            freq = "monthly"
        next_run_raw = request.form.get("next_run_date") or date.today().isoformat()
        next_run_date = datetime.strptime(next_run_raw, "%Y-%m-%d").date()
        end_raw = (request.form.get("end_date") or "").strip()
        end_date = datetime.strptime(end_raw, "%Y-%m-%d").date() if end_raw else None
        due_days = max(0, int(request.form.get("due_days") or 30))
        vat_rate = float(request.form.get("vat_rate") or 0) if tpl_type == "invoice" else 0.0
        auto_post = bool(request.form.get("auto_post"))
        notes = (request.form.get("notes") or "").strip()

        customer_id = _parse_uuid(request.form.get("customer_id")) if tpl_type == "invoice" else None
        vendor_id = _parse_uuid(request.form.get("vendor_id")) if tpl_type == "bill" else None

        lines = []
        if tpl_type == "invoice":
            descs = request.form.getlist("inv_description[]")
            qtys = request.form.getlist("inv_quantity[]")
            prices = request.form.getlist("inv_unit_price[]")
            for d, q, p in zip(descs, qtys, prices):
                d = d.strip()
                qv = float(q or 0)
                pv = float(p or 0)
                if d and qv > 0 and pv >= 0:
                    lines.append({"description": d, "quantity": qv, "unit_price": pv})
        else:
            accts = request.form.getlist("bill_account_id[]")
            descs = request.form.getlist("bill_description[]")
            amts = request.form.getlist("bill_amount[]")
            for a_id, d, amt in zip(accts, descs, amts):
                av = round(float(amt or 0), 2)
                if _parse_uuid(a_id) and av > 0:
                    lines.append({"account_id": a_id, "description": d.strip(), "amount": av})

        if not name:
            flash("Enter a schedule name.", "error")
        elif tpl_type == "invoice" and not customer_id:
            flash("Choose a customer for a recurring invoice.", "error")
        elif tpl_type == "bill" and not vendor_id:
            flash("Choose a vendor for a recurring bill.", "error")
        elif not lines:
            flash("Add at least one valid line item.", "error")
        else:
            tpl = RecurringTemplate(
                organization_id=org.id,
                name=name,
                template_type=tpl_type,
                customer_id=customer_id,
                vendor_id=vendor_id,
                frequency=freq,
                next_run_date=next_run_date,
                end_date=end_date,
                due_days=due_days,
                vat_rate=vat_rate,
                currency=org.currency_code,
                lines_json=json.dumps(lines),
                notes=notes,
                auto_post=auto_post,
                active=True,
                created_by=current_user.id,
            )
            db.session.add(tpl)
            db.session.flush()
            record_audit(
                "Invoicing", "recurring_template_created",
                entity_type="RecurringTemplate", entity_id=tpl.id, entity_label=tpl.name,
                details=f"Created {freq} recurring {tpl_type} '{tpl.name}' (next run {next_run_date}, est. {org.currency_symbol}{tpl.estimated_total:,.2f}).",
            )
            db.session.commit()
            flash(f"Recurring {tpl_type} schedule '{tpl.name}' created.", "success")
            return redirect(url_for("invoicing.recurring_list"))

    return render_template(
        "invoicing/recurring_form.html",
        customers=customers, vendors=vendors,
        expense_accounts=expense_accounts, catalog_items=catalog_items,
        today=date.today().isoformat(),
        default_vat_rate=org.default_vat_rate,
    )


@invoicing_bp.route("/recurring/<uuid:template_id>/run", methods=["POST"])
@login_required
def recurring_run_one(template_id):
    tpl = RecurringTemplate.query.filter_by(id=template_id).first_or_404()
    try:
        doc_type, doc_num, doc_id = _execute_recurring_template(tpl, current_user)
        db.session.commit()
        flash(f"Generated {doc_num} from '{tpl.name}'. Next run scheduled for {tpl.next_run_date}.", "success")
        if doc_type == "bill":
            return redirect(url_for("purchasing.bill_detail", bill_id=doc_id))
        return redirect(url_for("invoicing.invoice_detail", invoice_id=doc_id))
    except Exception as exc:
        db.session.rollback()
        flash(f"Could not generate recurring document: {exc}", "error")
        return redirect(url_for("invoicing.recurring_list"))


@invoicing_bp.route("/recurring/run-due", methods=["POST"])
@login_required
def recurring_run_due():
    templates = RecurringTemplate.query.filter_by(active=True).order_by(RecurringTemplate.next_run_date.asc()).all()
    due = [t for t in templates if t.is_due]
    if not due:
        flash("No recurring schedules are due today.", "info")
        return redirect(url_for("invoicing.recurring_list"))

    generated = []
    for tpl in due:
        _, doc_num, _ = _execute_recurring_template(tpl, current_user)
        generated.append(doc_num)
    db.session.commit()
    flash(f"Generated {len(generated)} due document(s): {', '.join(generated)}.", "success")
    return redirect(url_for("invoicing.recurring_list"))


@invoicing_bp.route("/recurring/<uuid:template_id>/toggle", methods=["POST"])
@login_required
def recurring_toggle(template_id):
    tpl = RecurringTemplate.query.filter_by(id=template_id).first_or_404()
    tpl.active = not tpl.active
    record_audit(
        "Invoicing", "recurring_template_toggled",
        entity_type="RecurringTemplate", entity_id=tpl.id, entity_label=tpl.name,
        details=f"{'Resumed' if tpl.active else 'Paused'} recurring schedule '{tpl.name}'.",
    )
    db.session.commit()
    flash(f"Recurring schedule '{tpl.name}' {'resumed' if tpl.active else 'paused'}.", "success")
    return redirect(url_for("invoicing.recurring_list"))


@invoicing_bp.route("/recurring/<uuid:template_id>/delete", methods=["POST"])
@login_required
@admin_required
def recurring_delete(template_id):
    tpl = RecurringTemplate.query.filter_by(id=template_id).first_or_404()
    name = tpl.name
    record_audit(
        "Invoicing", "recurring_template_deleted",
        entity_type="RecurringTemplate", entity_id=tpl.id, entity_label=name,
        details=f"Deleted recurring schedule '{name}'.",
    )
    db.session.delete(tpl)
    db.session.commit()
    flash(f"Deleted recurring schedule '{name}'.", "success")
    return redirect(url_for("invoicing.recurring_list"))
