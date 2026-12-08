"""Tenant-scoped Full Organisation Backup (.zip) builder and integrity verifier.

Every backup archive is strictly scoped to a single Organization (preserving
multi-tenant isolation) and contains:
  - data.json: complete relational snapshot of every table belonging to the org
  - spreadsheets/*.xlsx: human-readable Excel ledgers & schedules
  - attachments/*: all supporting receipt/document files on disk for this org
  - manifest.json: metadata, record counts, and SHA-256 checksums for every file
"""
import hashlib
import io
import json
import os
import zipfile
from datetime import date, datetime
from decimal import Decimal
import uuid

import openpyxl
from openpyxl.styles import Font, PatternFill

from app.models.accounting import (
    Account, Funder, Project, ProjectBudgetLine, JournalEntry, JournalLine,
    JournalAttachment, ProjectExpense,
)
from app.models.assets import FixedAsset
from app.models.audit import AuditLog
from app.models.banking import BankStatementImport, BankTransaction, ReconciliationDifference
from app.models.billing import SubscriptionPayment
from app.models.invoicing import (
    Customer, Invoice, InvoiceLine, InvoiceSettlement,
    CatalogItem, Quote, QuoteLine, CreditNote, RecurringTemplate,
)
from app.models.payments import InvoicePayment, PaymentSettings
from app.models.payroll import Employee, PayrollRun, Payslip
from app.models.purchasing import Vendor, Bill, BillLine, BillSettlement, PurchaseOrder, POLine, POAuditTrail
from app.models.tenant import User


BACKUP_TABLES = [
    ("users", User),
    ("funders", Funder),
    ("projects", Project),
    ("project_budget_lines", ProjectBudgetLine),
    ("accounts", Account),
    ("journal_entries", JournalEntry),
    ("journal_lines", JournalLine),
    ("journal_attachments", JournalAttachment),
    ("project_expenses", ProjectExpense),
    ("fixed_assets", FixedAsset),
    ("employees", Employee),
    ("payroll_runs", PayrollRun),
    ("payslips", Payslip),
    ("customers", Customer),
    ("catalog_items", CatalogItem),
    ("quotes", Quote),
    ("quote_lines", QuoteLine),
    ("invoices", Invoice),
    ("invoice_lines", InvoiceLine),
    ("invoice_settlements", InvoiceSettlement),
    ("credit_notes", CreditNote),
    ("recurring_templates", RecurringTemplate),
    ("vendors", Vendor),
    ("bills", Bill),
    ("bill_lines", BillLine),
    ("bill_settlements", BillSettlement),
    ("purchase_orders", PurchaseOrder),
    ("po_lines", POLine),
    ("po_audit_trails", POAuditTrail),
    ("bank_statement_imports", BankStatementImport),
    ("bank_transactions", BankTransaction),
    ("reconciliation_differences", ReconciliationDifference),
    ("payment_settings", PaymentSettings),
    ("invoice_payments", InvoicePayment),
    ("subscription_payments", SubscriptionPayment),
    ("audit_logs", AuditLog),
]

# Never export hashed passwords or encrypted gateway secrets in plain JSON dumps
REDACTED_FIELDS = {"password_hash", "paystack_secret_enc"}


def _serialize_value(val):
    if val is None:
        return None
    if isinstance(val, uuid.UUID):
        return str(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, Decimal):
        return float(val)
    return val


def _row_to_dict(obj):
    out = {}
    for col in obj.__table__.columns:
        if col.name in REDACTED_FIELDS:
            continue
        out[col.name] = _serialize_value(getattr(obj, col.name))
    return out


def _xlsx_bytes(sheets):
    """Build a multi-sheet styled Excel workbook in memory.
    sheets: list of (sheet_name, headers, rows)."""
    wb = openpyxl.Workbook()
    header_fill = PatternFill("solid", fgColor="081B34")
    header_font = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10)

    for idx, (title, headers, rows) in enumerate(sheets):
        ws = wb.active if idx == 0 else wb.create_sheet()
        ws.title = title[:31]
        ws.append(headers)
        for col_i in range(1, len(headers) + 1):
            c = ws.cell(row=1, column=col_i)
            c.fill = header_fill
            c.font = header_font
        for row in rows:
            ws.append([_serialize_value(v) for v in row])
            for col_i in range(1, len(headers) + 1):
                ws.cell(row=ws.max_row, column=col_i).font = body_font
        for col_i, h in enumerate(headers, start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(col_i)].width = max(14, min(len(str(h)) + 6, 36))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _sha256(data_bytes):
    return hashlib.sha256(data_bytes).hexdigest()


def build_org_backup_zip(org, exported_by_username, app_instance=None):
    """Build a complete, SHA-256 verified ZIP backup for a single Organization.
    Returns (zip_bytes_io, summary_dict)."""
    org_id = org.id
    exported_at = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"

    snapshot = {
        "schema_version": "1.0",
        "exported_at": exported_at,
        "exported_by": exported_by_username,
        "organization": {
            "id": str(org.id),
            "name": org.name,
            "slug": org.slug,
            "country": org.country,
            "base_currency": org.base_currency,
            "org_type": org.org_type,
            "books_locked_until": org.books_locked_until.isoformat() if org.books_locked_until else None,
            "paye_reference": org.paye_reference,
            "accounts_office_reference": org.accounts_office_reference,
            "charity_number": org.charity_number,
        },
        "tables": {},
    }
    counts = {}

    for tbl_name, model in BACKUP_TABLES:
        rows = model.query.filter_by(organization_id=org_id).all()
        snapshot["tables"][tbl_name] = [_row_to_dict(r) for r in rows]
        counts[tbl_name] = len(rows)

    files_to_write = {}

    # 1. Machine-readable JSON snapshot
    files_to_write["data.json"] = json.dumps(snapshot, indent=2, default=str).encode("utf-8")

    # 2. Human-readable Excel ledgers & schedules
    accts = Account.query.filter_by(organization_id=org_id).order_by(Account.code).all()
    acct_map = {a.id: a for a in accts}
    jes = JournalEntry.query.filter_by(organization_id=org_id).order_by(JournalEntry.entry_date, JournalEntry.id).all()
    gl_rows = []
    for je in jes:
        for l in je.lines:
            a = acct_map.get(l.account_id)
            gl_rows.append([
                je.entry_date, je.reference or "", je.source or "", je.memo or "",
                a.code if a else "", a.name if a else "", a.currency if a else "",
                l.debit, l.credit, l.exchange_rate, l.debit_base, l.credit_base, l.description or "",
            ])
    files_to_write["spreadsheets/Accounting_and_GL.xlsx"] = _xlsx_bytes([
        ("Chart of Accounts", ["Code", "Name", "Type", "Currency", "Cash/Bank", "Contra", "Account No", "Branch"],
         [[a.code, a.name, a.type, a.currency, a.is_cash_or_bank, a.contra, a.account_number or "", a.bank_branch or ""] for a in accts]),
        ("General Ledger", ["Date", "Reference", "Source", "Memo", "Account Code", "Account Name", "Currency",
                            "Debit", "Credit", "Exch Rate", f"Debit ({org.currency_code})", f"Credit ({org.currency_code})", "Line Description"],
         gl_rows),
    ])

    invs = Invoice.query.filter_by(organization_id=org_id).order_by(Invoice.issue_date).all()
    bills = Bill.query.filter_by(organization_id=org_id).order_by(Bill.bill_date).all()
    pos = PurchaseOrder.query.filter_by(organization_id=org_id).order_by(PurchaseOrder.po_date).all()
    files_to_write["spreadsheets/Sales_and_Purchasing.xlsx"] = _xlsx_bytes([
        ("Invoices", ["Invoice #", "Customer", "Issue Date", "Due Date", "Status", "Currency", "Subtotal", "VAT", "Total", "Paid Date"],
         [[i.invoice_number, i.customer.name if i.customer else "", i.issue_date, i.due_date, i.status, i.currency, i.subtotal, i.vat_amount, i.total, i.paid_date] for i in invs]),
        ("Vendor Bills", ["Bill #", "Vendor", "Bill Date", "Due Date", "Status", "Total", "Paid Date", "Reference"],
         [[b.bill_number, b.vendor.name if b.vendor else "", b.bill_date, b.due_date, b.status, b.total, b.paid_date, b.reference or ""] for b in bills]),
        ("Purchase Orders", ["PO #", "Vendor", "Project/Job", "PO Date", "Status", "Total", "Reference"],
         [[p.po_number, p.vendor.name if p.vendor else "", p.project.name if p.project else "", p.po_date, p.status, p.total, p.reference or ""] for p in pos]),
    ])

    emps = Employee.query.filter_by(organization_id=org_id).order_by(Employee.full_name).all()
    assets = FixedAsset.query.filter_by(organization_id=org_id).order_by(FixedAsset.acquisition_date).all()
    logs = AuditLog.query.filter_by(organization_id=org_id).order_by(AuditLog.timestamp.desc()).all()
    files_to_write["spreadsheets/Payroll_Assets_Audit.xlsx"] = _xlsx_bytes([
        ("Employees", ["Staff ID", "Full Name", "Role", "Basic Salary", "Tax Code", "NI Category", "Active"],
         [[e.staff_id or "", e.full_name, e.role_title or "", e.basic_salary, e.tax_code or "", e.ni_category or "", e.active] for e in emps]),
        ("Fixed Assets", ["Name", "Category", "Acquired", "Cost", "Salvage", "Useful Life (Yrs)", "Status", "Custodian", "Location"],
         [[a.name, a.category, a.acquisition_date, a.cost, a.salvage_value, a.useful_life_years, a.status, a.custodian or "", a.location or ""] for a in assets]),
        ("Audit Trail", ["Timestamp (UTC)", "User", "Role", "IP", "Module", "Action", "Entity", "Details", "SHA-256 Hash"],
         [[l.timestamp, l.username or "", l.user_role or "", l.ip_address or "", l.module, l.action, l.entity_label or l.entity_type or "", l.details or "", l.current_hash] for l in logs]),
    ])

    # 3. Supporting attachments on disk for this organisation
    att_count = 0
    if app_instance is not None:
        from app.attachments import attachment_path
        attachments = JournalAttachment.query.filter_by(organization_id=org_id).all()
        for att in attachments:
            disk_path = attachment_path(app_instance, org_id, att.stored_filename)
            if os.path.isfile(disk_path):
                with open(disk_path, "rb") as fh:
                    safe_name = os.path.basename(att.original_filename or att.stored_filename)
                    arc_name = f"attachments/{att.stored_filename}_{safe_name}"
                    files_to_write[arc_name] = fh.read()
                    att_count += 1

    # 4. SHA-256 Manifest
    checksums = {name: _sha256(content) for name, content in sorted(files_to_write.items())}
    manifest = {
        "product": "Acquiral",
        "backup_format": "acquiral-org-backup-v1",
        "organization_id": str(org.id),
        "organization_name": org.name,
        "country": org.country,
        "org_type": org.org_type,
        "exported_at": exported_at,
        "exported_by": exported_by_username,
        "record_counts": counts,
        "attachments_included": att_count,
        "total_records": sum(counts.values()),
        "sha256_checksums": checksums,
    }
    manifest_bytes = json.dumps(manifest, indent=2).encode("utf-8")

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", manifest_bytes)
        for name, content in sorted(files_to_write.items()):
            zf.writestr(name, content)
    zip_buf.seek(0)
    return zip_buf, manifest


def verify_backup_zip(file_bytes):
    """Validates an uploaded Acquiral backup ZIP against its manifest.json SHA-256 checksums.
    Returns (is_valid: bool, message: str, manifest: dict | None)."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(file_bytes), "r")
    except zipfile.BadZipFile:
        return False, "The uploaded file is not a valid ZIP archive.", None

    with zf:
        if "manifest.json" not in zf.namelist():
            return False, "Missing manifest.json — this does not appear to be an Acquiral backup archive.", None
        try:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        except Exception:
            return False, "manifest.json is corrupted or unreadable.", None

        checksums = manifest.get("sha256_checksums")
        if not isinstance(checksums, dict) or not checksums:
            return False, "manifest.json does not contain file checksums.", manifest

        for fname, expected_hash in checksums.items():
            if fname not in zf.namelist():
                return False, f"Integrity check failed: missing file '{fname}' in archive.", manifest
            actual_hash = _sha256(zf.read(fname))
            if actual_hash != expected_hash:
                return False, f"Integrity check failed: '{fname}' has been modified (SHA-256 mismatch).", manifest

    return (
        True,
        f"Backup verified intact: {len(checksums)} files matched SHA-256 checksums "
        f"({manifest.get('total_records', 0)} records for '{manifest.get('organization_name', 'Unknown')}').",
        manifest,
    )
