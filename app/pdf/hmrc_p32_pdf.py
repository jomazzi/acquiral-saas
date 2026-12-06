"""HMRC P32 Employer Payment Record PDF generator for UK organisations.

Summarises monthly PAYE Income Tax, Class 1 Employee & Employer National
Insurance, Employment Allowance offset, and Student / Postgraduate Loan
deductions payable to HM Revenue & Customs (HMRC) by the 22nd of the
following tax month (electronic payment deadline).
"""
import io
from datetime import date

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

from app.pdf.common import (
    NAVY_900, GOLD_400, BORDER, MUTED, BG,
    STYLE_TITLE, STYLE_BRAND, STYLE_MUTED, STYLE_MUTED_RIGHT, STYLE_BODY, STYLE_LABEL,
    new_document, money, footer,
)


def _hmrc_payment_deadline(run):
    """Electronic HMRC PAYE payment due date is the 22nd of the next calendar month."""
    y, m = run.period_year, run.period_month
    if m == 12:
        y, m = y + 1, 1
    else:
        m += 1
    return date(y, m, 22)


def generate_hmrc_p32_pdf(run, org, app_name="Acquiral", company_name="Admiral Sentinel"):
    """Returns a BytesIO containing a single-page HMRC P32 Employer Payment Record PDF."""
    buf = io.BytesIO()
    sym = "£"
    totals = run.totals
    tax_year = run.tax_year or ""
    tax_month = run.tax_month or ""
    deadline = _hmrc_payment_deadline(run)

    doc = new_document(buf, title=f"HMRC P32 — {org.name} — {run.label}")
    story = []

    header_table = Table(
        [[Paragraph(f'<font color="#D4A017">●</font> {org.name if org else app_name}', STYLE_BRAND),
          Paragraph("HMRC P32 SUMMARY", STYLE_TITLE)]],
        colWidths=[None, None],
    )
    header_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
    ]))
    story.append(header_table)
    story.append(Spacer(1, 4))
    story.append(Paragraph(
        f"Employer Payment Record &mdash; {run.label}"
        + (f" (Tax Year {tax_year}, Tax Month {tax_month})" if tax_year else ""),
        STYLE_MUTED_RIGHT,
    ))
    story.append(Spacer(1, 14))

    # Employer details block
    emp_rows = [
        [Paragraph("EMPLOYER", STYLE_LABEL), Paragraph("PAYE REFERENCE", STYLE_LABEL), Paragraph("ACCOUNTS OFFICE REF", STYLE_LABEL)],
        [Paragraph(f"<b>{org.name}</b>" + (f"<br/>Charity No: {org.charity_number}" if org.charity_number else ""), STYLE_BODY),
         Paragraph(org.paye_reference or "Not set (update in UK Employer Settings)", STYLE_BODY),
         Paragraph(org.accounts_office_reference or "Not set", STYLE_BODY)],
    ]
    emp_table = Table(emp_rows, colWidths=[None, 52 * mm, 52 * mm])
    emp_table.setStyle(TableStyle([
        ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
        ("BOTTOMPADDING", (0, 1), (-1, 1), 10),
        ("LINEBELOW", (0, 1), (-1, 1), 0.5, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story.append(emp_table)
    story.append(Spacer(1, 14))

    # P32 liability breakdown
    rows = [
        [Paragraph("HMRC P32 COMPONENT", STYLE_LABEL), Paragraph("AMOUNT (GBP)", STYLE_LABEL)],
        ["Income Tax (PAYE) deducted from employees", money(totals["paye"], sym)],
        ["Class 1 Employee National Insurance (Primary)", money(totals["employee_ni"], sym)],
        ["Class 1 Employer National Insurance (Secondary, gross)", money(totals["employer_ni"], sym)],
        ["Less: Employment Allowance claimed this period", f"-{money(totals['employment_allowance_used'], sym)}"],
        ["Net Employer National Insurance payable", money(totals["net_employer_ni"], sym)],
        ["Student Loan deductions (Plans 1, 2, 4, 5)", money(totals["student_loan"], sym)],
        ["Postgraduate Loan deductions", money(totals["postgrad_loan_deduction"], sym)],
        [Paragraph("<b>TOTAL DUE TO HMRC</b>", STYLE_BODY),
         Paragraph(f"<b>{money(totals['hmrc_total_due'], sym)}</b>", STYLE_BODY)],
    ]
    p32_table = Table(rows, colWidths=[None, 42 * mm])
    p32_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), BG),
        ("FONTSIZE", (0, 1), (-1, -1), 9.5),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW", (0, 0), (-1, 0), 0.75, NAVY_900),
        ("LINEBELOW", (0, 1), (-1, -2), 0.4, BORDER),
        ("LINEABOVE", (0, -1), (-1, -1), 1.2, GOLD_400),
        ("BACKGROUND", (0, -1), (-1, -1), BG),
    ]))
    story.append(p32_table)
    story.append(Spacer(1, 14))

    # Pension memo (paid separately to workplace pension provider, NOT HMRC)
    pension_total = round(totals["pension_employee"] + totals["pension_employer"], 2)
    story.append(Paragraph("MEMO — WORKPLACE PENSION (PAID TO PENSION PROVIDER, NOT HMRC)", STYLE_LABEL))
    story.append(Spacer(1, 4))
    pen_rows = [
        ["Employee Workplace Pension contributions", money(totals["pension_employee"], sym)],
        ["Employer Workplace Pension contributions", money(totals["pension_employer"], sym)],
        [Paragraph("<b>Total Payable to Pension Provider</b>", STYLE_BODY),
         Paragraph(f"<b>{money(pension_total, sym)}</b>", STYLE_BODY)],
    ]
    pen_table = Table(pen_rows, colWidths=[None, 42 * mm])
    pen_table.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 9.5),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LINEBELOW", (0, 0), (-1, -2), 0.4, BORDER),
        ("LINEABOVE", (0, -1), (-1, -1), 0.75, NAVY_900),
    ]))
    story.append(pen_table)
    story.append(Spacer(1, 16))

    pay_date_str = run.pay_date.strftime("%d %b %Y") if run.pay_date else run.label
    story.append(Paragraph(
        f"<b>HMRC Payment Reference:</b> Use your 13-character Accounts Office Reference "
        f"({org.accounts_office_reference or 'not yet entered'}).<br/>"
        f"<b>Pay Date:</b> {pay_date_str} &nbsp;|&nbsp; "
        f"<b>Electronic Payment Deadline:</b> {deadline.strftime('%d %b %Y')} (22nd of following tax month; 19th if paying by post).<br/>"
        f"<b>Employees in Run:</b> {len(run.payslips)} &nbsp;|&nbsp; "
        f"<b>Total Gross Pay:</b> {money(totals['gross'], sym)} &nbsp;|&nbsp; "
        f"<b>Total Net Pay:</b> {money(totals['net_pay'], sym)}",
        STYLE_MUTED,
    ))
    story.append(Spacer(1, 10))
    story.append(Paragraph(
        "Note: UK employers must submit an RTI Full Payment Submission (FPS) to HMRC on or before payday. "
        "Use the accompanying RTI FPS Summary CSV from Acquiral to verify or submit via HMRC Basic PAYE Tools "
        "or an HMRC-recognised RTI gateway.",
        STYLE_MUTED,
    ))

    doc.build(story, onFirstPage=footer(app_name, company_name), onLaterPages=footer(app_name, company_name))
    buf.seek(0)
    return buf
