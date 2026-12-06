import io

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

from app.pdf.common import (
    NAVY_900, GOLD_400, BORDER, MUTED, BG,
    STYLE_TITLE, STYLE_BRAND, STYLE_MUTED, STYLE_MUTED_RIGHT, STYLE_BODY, STYLE_LABEL,
    new_document, money, footer,
)


def _kv_table(title, rows, total_label, total_value, symbol):
    data = [[Paragraph(title, STYLE_LABEL), ""]]
    for label, value in rows:
        data.append([label, money(value, symbol)])
    data.append([Paragraph(f"<b>{total_label}</b>", STYLE_BODY),
                 Paragraph(f"<b>{money(total_value, symbol)}</b>", STYLE_BODY)])
    t = Table(data, colWidths=[48 * mm, 32 * mm])
    t.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 9.0),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("SPAN", (0, 0), (1, 0)),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, NAVY_900),
        ("LINEABOVE", (0, -1), (-1, -1), 0.5, BORDER),
    ]))
    return t


def _generate_uk_payslip_pdf(payslip, run, org, app_name, company_name):
    """UK Statutory Payslip (GBP) compliant with Employment Rights Act 1996
    display conventions: Tax Code, NI Number, NI Category, Pay Date, Tax Month,
    Income Tax, Employee NI, Workplace Pension, Student/Postgrad Loan, YTD totals,
    and Employer Contributions."""
    buf = io.BytesIO()
    sym = "£"
    employee = payslip.employee
    doc = new_document(buf, title=f"Payslip — {employee.full_name} — {run.label}")
    story = []

    header_table = Table(
        [[Paragraph(f'<font color="#D4A017">●</font> {org.name if org else app_name}', STYLE_BRAND),
          Paragraph("PAYSLIP", STYLE_TITLE)]],
        colWidths=[None, None],
    )
    header_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
    ]))
    story.append(header_table)
    story.append(Spacer(1, 3))

    pay_date_str = run.pay_date.strftime("%d %b %Y") if run.pay_date else run.label
    meta_parts = [f"Pay Period: {run.label}", f"Pay Date: {pay_date_str}"]
    if run.tax_year:
        meta_parts.append(f"Tax Year: {run.tax_year} (Month {run.tax_month or ''})")
    if org and org.paye_reference:
        meta_parts.append(f"PAYE Ref: {org.paye_reference}")
    story.append(Paragraph(" &nbsp;|&nbsp; ".join(meta_parts), STYLE_MUTED_RIGHT))
    story.append(Spacer(1, 14))

    # Employee statutory details
    emp_rows = [
        [Paragraph("EMPLOYEE", STYLE_LABEL), Paragraph("STAFF ID", STYLE_LABEL),
         Paragraph("NI NUMBER", STYLE_LABEL), Paragraph("TAX CODE / NI CAT", STYLE_LABEL)],
        [Paragraph(f"<b>{employee.full_name}</b>" + (f"<br/>{employee.role_title}" if employee.role_title else ""), STYLE_BODY),
         Paragraph(employee.staff_id or "—", STYLE_BODY),
         Paragraph(employee.ni_number or "—", STYLE_BODY),
         Paragraph(f"{payslip.tax_code_used or employee.tax_code or '1257L'} / Cat {payslip.ni_category_used or employee.ni_category or 'A'}", STYLE_BODY)],
    ]
    emp_table = Table(emp_rows, colWidths=[None, 30 * mm, 36 * mm, 42 * mm])
    emp_table.setStyle(TableStyle([
        ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
        ("BOTTOMPADDING", (0, 1), (-1, 1), 9),
        ("LINEBELOW", (0, 1), (-1, 1), 0.5, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    story.append(emp_table)
    story.append(Spacer(1, 12))

    # Earnings & Deductions
    basic = employee.basic_salary or 0.0
    other = employee.other_allowance or 0.0
    bonus = payslip.bonus or 0.0
    earn_rows = [("Basic Salary", basic)]
    if other:
        earn_rows.append(("Taxable Allowance", other))
    if bonus:
        earn_rows.append(("Bonus / One-off", bonus))

    ded_rows = [
        ("PAYE Income Tax", payslip.paye or 0.0),
        ("National Insurance (Emp.)", payslip.employee_ni or 0.0),
        ("Workplace Pension (Emp.)", payslip.pension_employee or 0.0),
    ]
    if payslip.student_loan:
        ded_rows.append(("Student Loan", payslip.student_loan))
    if payslip.postgrad_loan_deduction:
        ded_rows.append(("Postgraduate Loan", payslip.postgrad_loan_deduction))

    total_ded = round(
        (payslip.paye or 0.0) + (payslip.employee_ni or 0.0) + (payslip.pension_employee or 0.0)
        + (payslip.student_loan or 0.0) + (payslip.postgrad_loan_deduction or 0.0), 2
    )

    earnings = _kv_table("EARNINGS", earn_rows, "Gross Pay", payslip.gross, sym)
    deductions = _kv_table("DEDUCTIONS", ded_rows, "Total Deductions", total_ded, sym)

    side_by_side = Table([[earnings, deductions]], colWidths=[85 * mm, 85 * mm])
    side_by_side.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(side_by_side)
    story.append(Spacer(1, 14))

    net_table = Table([["NET PAY", money(payslip.net_pay, sym)]], colWidths=[48 * mm, 32 * mm], hAlign="LEFT")
    net_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), NAVY_900),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.white),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 12),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (0, 0), 10),
        ("RIGHTPADDING", (1, 0), (1, 0), 10),
        ("LINEBELOW", (0, 0), (-1, 0), 2, GOLD_400),
    ]))
    story.append(net_table)
    story.append(Spacer(1, 14))

    # Year-to-date summary (UK tax year)
    story.append(Paragraph(f"YEAR-TO-DATE SUMMARY ({run.tax_year or 'CURRENT TAX YEAR'})", STYLE_LABEL))
    story.append(Spacer(1, 4))
    ytd_rows = [
        ["YTD Gross Pay", "YTD Income Tax", "YTD Employee NI", "YTD Pension (Emp.)", "YTD Student Loans"],
        [
            money(payslip.ytd_gross or payslip.gross, sym),
            money(payslip.ytd_tax or payslip.paye, sym),
            money(payslip.ytd_employee_ni or payslip.employee_ni, sym),
            money(payslip.ytd_pension_employee or payslip.pension_employee, sym),
            money(payslip.ytd_student_loan or ((payslip.student_loan or 0) + (payslip.postgrad_loan_deduction or 0)), sym),
        ],
    ]
    ytd_table = Table(ytd_rows, colWidths=[34 * mm] * 5)
    ytd_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), BG),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, BORDER),
    ]))
    story.append(ytd_table)
    story.append(Spacer(1, 14))

    story.append(Paragraph(
        f"Employer contributions (not deducted from pay): "
        f"Employer NI: <b>{money(payslip.employer_ni or 0.0, sym)}</b> &nbsp;|&nbsp; "
        f"Employer Workplace Pension: <b>{money(payslip.pension_employer or 0.0, sym)}</b>",
        STYLE_MUTED,
    ))

    doc.build(story, onFirstPage=footer(app_name, company_name), onLaterPages=footer(app_name, company_name))
    buf.seek(0)
    return buf


def generate_payslip_pdf(payslip, run, app_name="Acquiral", company_name="Admiral Sentinel", org=None):
    """Returns a BytesIO of a single-page payslip PDF for one Payslip
    within a PayrollRun. Renders UK Statutory GBP payslip for UK orgs,
    and Nigerian Naira (NTA 2025) payslip for Nigerian orgs."""
    if org is not None and getattr(org, "is_uk", False):
        return _generate_uk_payslip_pdf(payslip, run, org, app_name, company_name)

    buf = io.BytesIO()
    employee = payslip.employee
    doc = new_document(buf, title=f"Payslip — {employee.full_name} — {run.label}")

    story = []

    header_table = Table(
        [[Paragraph(f'<font color="#D4A017">●</font> {org.name if org else app_name}', STYLE_BRAND),
          Paragraph("PAYSLIP", STYLE_TITLE)]],
        colWidths=[None, None],
    )
    header_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
    ]))
    story.append(header_table)
    story.append(Spacer(1, 4))
    story.append(Paragraph(f"Pay period: {run.label}", STYLE_MUTED_RIGHT))
    story.append(Spacer(1, 16))

    # Employee details
    emp_rows = [
        [Paragraph("EMPLOYEE", STYLE_LABEL), Paragraph("STAFF ID", STYLE_LABEL), Paragraph("ROLE", STYLE_LABEL)],
        [Paragraph(f"<b>{employee.full_name}</b>", STYLE_BODY),
         Paragraph(employee.staff_id or "—", STYLE_BODY),
         Paragraph(employee.role_title or "—", STYLE_BODY)],
    ]
    emp_table = Table(emp_rows, colWidths=[None, 45 * mm, 55 * mm])
    emp_table.setStyle(TableStyle([
        ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
        ("BOTTOMPADDING", (0, 1), (-1, 1), 10),
        ("LINEBELOW", (0, 1), (-1, 1), 0.5, BORDER),
    ]))
    story.append(emp_table)
    story.append(Spacer(1, 14))

    basic = employee.basic_salary or 0
    housing = employee.housing_allowance or 0
    transport = employee.transport_allowance or 0
    other = employee.other_allowance or 0
    bonus = payslip.bonus or 0

    earnings = _kv_table(
        "EARNINGS",
        [("Basic Salary", basic), ("Housing Allowance", housing),
         ("Transport Allowance", transport), ("Other Allowance", other),
         ("Bonus", bonus)],
        "Gross Pay", payslip.gross, "₦",
    )
    deductions = _kv_table(
        "DEDUCTIONS",
        [("Pension (Employee, 8%)", payslip.pension_employee),
         ("NHF", payslip.nhf), ("PAYE Tax", payslip.paye)],
        "Total Deductions", payslip.pension_employee + payslip.nhf + payslip.paye, "₦",
    )

    side_by_side = Table([[earnings, deductions]], colWidths=[85 * mm, 85 * mm])
    side_by_side.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(side_by_side)
    story.append(Spacer(1, 14))

    net_table = Table([["NET PAY", money(payslip.net_pay)]], colWidths=[45 * mm, 35 * mm], hAlign="LEFT")
    net_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), NAVY_900),
        ("TEXTCOLOR", (0, 0), (-1, -1), colors.white),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 12),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (0, 0), 10),
        ("RIGHTPADDING", (1, 0), (1, 0), 10),
        ("LINEBELOW", (0, 0), (-1, 0), 2, GOLD_400),
    ]))
    story.append(net_table)

    story.append(Spacer(1, 18))
    story.append(Paragraph(
        f"Employer pension contribution (10%, not deducted from pay): {money(payslip.pension_employer)}",
        STYLE_BODY,
    ))

    doc.build(story, onFirstPage=footer(app_name, company_name), onLaterPages=footer(app_name, company_name))
    buf.seek(0)
    return buf
