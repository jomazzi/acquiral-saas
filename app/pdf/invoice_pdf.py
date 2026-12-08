import io

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

from app.pdf.common import (
    NAVY_900, GOLD_400, BORDER, MUTED,
    STYLE_TITLE, STYLE_BRAND, STYLE_MUTED, STYLE_MUTED_RIGHT, STYLE_BODY, STYLE_LABEL, STYLE_H2,
    new_document, money, footer, current_org_pdf_branding, build_brand_header,
)


def generate_invoice_pdf(invoice, app_name="Acquiral", company_name="Admiral Sentinel", pay_url=None, org_name=None):
    """Returns a BytesIO of a single-page invoice PDF for the given
    Invoice ORM object (with its Customer and InvoiceLine relationships
    already loaded/loadable)."""
    from app.models.accounting import currency_symbol
    buf = io.BytesIO()
    heading_brand = org_name or app_name
    doc = new_document(buf, title=f"{invoice.invoice_number} — {heading_brand}")
    symbol = currency_symbol(invoice.currency or "NGN")

    story = []
    branding = current_org_pdf_branding()
    brand_primary = branding["primary"]
    brand_accent = branding["accent"]

    # Header: subscriber logo + organisation name on the left, "INVOICE" on the right.
    story.append(build_brand_header(heading_brand, "INVOICE", doc_width=doc.width, branding=branding))
    story.append(Spacer(1, 4))

    meta_table = Table(
        [["", Paragraph(f"<b>{invoice.invoice_number}</b>", STYLE_MUTED_RIGHT)],
         ["", Paragraph(f"Issued: {invoice.issue_date.strftime('%d %b %Y')}", STYLE_MUTED_RIGHT)],
         ["", Paragraph(f"Due: {invoice.due_date.strftime('%d %b %Y')}" if invoice.due_date else "Due on receipt", STYLE_MUTED_RIGHT)],
         ["", Paragraph(f"Status: {invoice.status.upper()}", STYLE_MUTED_RIGHT)]],
        colWidths=[None, None],
    )
    story.append(meta_table)
    story.append(Spacer(1, 14))

    # Bill To block
    customer = invoice.customer
    bill_to_lines = [f"<b>{customer.name}</b>"]
    if customer.address:
        bill_to_lines.append(customer.address.replace("\n", "<br/>"))
    if customer.email:
        bill_to_lines.append(customer.email)
    if customer.phone:
        bill_to_lines.append(customer.phone)

    story.append(Paragraph("BILL TO", STYLE_LABEL))
    story.append(Paragraph("<br/>".join(bill_to_lines), STYLE_BODY))
    story.append(Spacer(1, 16))

    # Line items table
    rows = [["Description", "Qty", "Unit Price", "Amount"]]
    for line in invoice.lines:
        rows.append([
            line.description,
            f"{line.quantity:g}",
            money(line.unit_price, symbol),
            money(line.amount, symbol),
        ])

    items_table = Table(rows, colWidths=[None, 22 * mm, 32 * mm, 32 * mm], repeatRows=1)
    items_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), brand_primary),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9.5),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("ALIGN", (0, 0), (0, -1), "LEFT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, brand_primary),
        ("LINEBELOW", (0, 1), (-1, -2), 0.5, BORDER),
        ("LINEBELOW", (0, -1), (-1, -1), 0.5, BORDER),
    ]))
    story.append(items_table)
    story.append(Spacer(1, 10))

    # Totals block, right-aligned
    totals_rows = [["Subtotal", money(invoice.subtotal, symbol)]]
    if invoice.vat_rate:
        totals_rows.append([f"VAT ({invoice.vat_rate:g}%)", money(invoice.vat_amount, symbol)])
    totals_rows.append(["Total Due", money(invoice.total, symbol)])

    totals_table = Table(totals_rows, colWidths=[40 * mm, 32 * mm], hAlign="RIGHT")
    totals_style = [
        ("FONTNAME", (0, 0), (-1, -2), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 9.5),
        ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
        ("TEXTCOLOR", (0, 0), (-1, -2), MUTED),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, -1), (-1, -1), 12),
        ("TEXTCOLOR", (0, -1), (-1, -1), NAVY_900),
        ("LINEABOVE", (0, -1), (-1, -1), 1, GOLD_400),
        ("TOPPADDING", (0, -1), (-1, -1), 6),
    ]
    totals_table.setStyle(TableStyle(totals_style))
    story.append(totals_table)

    if invoice.notes:
        story.append(Spacer(1, 18))
        story.append(Paragraph("NOTES", STYLE_LABEL))
        story.append(Paragraph(invoice.notes.replace("\n", "<br/>"), STYLE_BODY))

    if pay_url and invoice.status == "sent":
        story.append(Spacer(1, 18))
        story.append(Paragraph("PAY ONLINE", STYLE_LABEL))
        story.append(Paragraph(f'<link href="{pay_url}" color="#1F4E8C">{pay_url}</link>', STYLE_BODY))

    doc.build(story, onFirstPage=footer(app_name, company_name), onLaterPages=footer(app_name, company_name))
    buf.seek(0)
    return buf


def generate_quote_pdf(quote, app_name="Acquiral", company_name="Admiral Sentinel", org_name=None):
    """Returns a BytesIO of a branded Quote / Estimate PDF."""
    from app.models.accounting import currency_symbol
    buf = io.BytesIO()
    heading_brand = org_name or app_name
    doc = new_document(buf, title=f"{quote.quote_number} — {heading_brand}")
    symbol = currency_symbol(quote.currency or "NGN")

    story = []
    branding = current_org_pdf_branding()
    brand_primary = branding["primary"]
    brand_accent = branding["accent"]
    story.append(build_brand_header(heading_brand, "QUOTE / ESTIMATE", doc_width=doc.width, branding=branding))
    story.append(Spacer(1, 4))

    meta_table = Table(
        [["", Paragraph(f"<b>{quote.quote_number}</b>", STYLE_MUTED_RIGHT)],
         ["", Paragraph(f"Quote Date: {quote.quote_date.strftime('%d %b %Y')}", STYLE_MUTED_RIGHT)],
         ["", Paragraph(f"Valid Until: {quote.valid_until.strftime('%d %b %Y')}" if quote.valid_until else "Valid for 30 days", STYLE_MUTED_RIGHT)],
         ["", Paragraph(f"Status: {quote.status.upper()}", STYLE_MUTED_RIGHT)]],
        colWidths=[None, None],
    )
    story.append(meta_table)
    story.append(Spacer(1, 14))

    customer = quote.customer
    bill_to_lines = [f"<b>{customer.name}</b>"]
    if customer.address:
        bill_to_lines.append(customer.address.replace("\n", "<br/>"))
    if customer.email:
        bill_to_lines.append(customer.email)
    if customer.phone:
        bill_to_lines.append(customer.phone)

    story.append(Paragraph("PREPARED FOR", STYLE_LABEL))
    story.append(Paragraph("<br/>".join(bill_to_lines), STYLE_BODY))
    story.append(Spacer(1, 14))

    rows = [["Description", "Unit", "Qty", "Unit Price", "Amount"]]
    for line in quote.lines:
        rows.append([
            Paragraph(line.description or "", STYLE_BODY),
            line.unit or "—",
            f"{line.quantity:g}",
            money(line.unit_price, symbol),
            money(line.amount, symbol),
        ])
    t = Table(rows, colWidths=[72 * mm, 20 * mm, 16 * mm, 32 * mm, 34 * mm], repeatRows=1)
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), brand_primary),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("LINEBELOW", (0, 1), (-1, -1), 0.4, BORDER),
    ]))
    story.append(t)
    story.append(Spacer(1, 10))

    tot_rows = [["", "Subtotal", money(quote.subtotal, symbol)]]
    if quote.vat_rate:
        tot_rows.append(["", f"VAT ({quote.vat_rate:g}%)", money(quote.vat_amount, symbol)])
    tot_rows.append(["", "Estimated Total", money(quote.total, symbol)])
    tt = Table(tot_rows, colWidths=[90 * mm, 46 * mm, 38 * mm])
    tt.setStyle(TableStyle([
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("FONTSIZE", (0, 0), (-1, -1), 9.5),
        ("FONTNAME", (1, -1), (-1, -1), "Helvetica-Bold"),
        ("LINEABOVE", (1, -1), (-1, -1), 1, brand_accent),
        ("TOPPADDING", (0, -1), (-1, -1), 7),
    ]))
    story.append(tt)

    if quote.notes:
        story.append(Spacer(1, 14))
        story.append(Paragraph("NOTES &amp; TERMS", STYLE_LABEL))
        story.append(Paragraph(quote.notes.replace("\n", "<br/>"), STYLE_BODY))

    doc.build(story, onFirstPage=footer(app_name, company_name), onLaterPages=footer(app_name, company_name))
    buf.seek(0)
    return buf


def generate_statement_pdf(
    party_type,
    party,
    start,
    end,
    opening_balance,
    transactions,
    closing_balance,
    currency_code="NGN",
    app_name="Acquiral",
    company_name="Admiral Sentinel",
    org_name=None,
):
    """Generates a branded Customer or Vendor Account Statement PDF."""
    from app.models.accounting import currency_symbol

    buf = io.BytesIO()
    heading_brand = org_name or app_name
    title_label = "CUSTOMER STATEMENT" if party_type == "customer" else "VENDOR STATEMENT"
    doc = new_document(buf, title=f"{title_label} — {party.name}")
    symbol = currency_symbol(currency_code or "NGN")

    story = []
    branding = current_org_pdf_branding()
    brand_primary = branding["primary"]
    brand_accent = branding["accent"]
    story.append(build_brand_header(heading_brand, title_label, doc_width=doc.width, branding=branding))
    story.append(Spacer(1, 6))

    meta_table = Table(
        [
            [Paragraph("ACCOUNT HOLDER", STYLE_LABEL), Paragraph(f"<b>Period:</b> {start.strftime('%d %b %Y')} to {end.strftime('%d %b %Y')}", STYLE_MUTED_RIGHT)],
            [Paragraph(f"<b>{party.name}</b>" + (f"<br/>{party.email}" if party.email else "") + (f"<br/>{party.phone}" if party.phone else ""), STYLE_BODY),
             Paragraph(f"<b>Closing Balance Due: {money(closing_balance, symbol)}</b>", STYLE_MUTED_RIGHT)],
        ],
        colWidths=[95 * mm, 79 * mm],
    )
    meta_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(meta_table)
    story.append(Spacer(1, 14))

    rows = [["Date", "Reference", "Description", "Charges", "Payments / Credits", "Balance"]]
    rows.append([start.strftime("%d %b %Y"), "—", "Opening Balance", "", "", money(opening_balance, symbol)])
    for tx in transactions:
        rows.append([
            tx["date"].strftime("%d %b %Y"),
            tx["ref"],
            Paragraph(tx["description"] or "", STYLE_BODY),
            money(tx["charge"], symbol) if tx["charge"] else "",
            money(tx["credit"], symbol) if tx["credit"] else "",
            money(tx["balance"], symbol),
        ])
    rows.append([end.strftime("%d %b %Y"), "—", "Closing Balance Due", "", "", money(closing_balance, symbol)])

    tbl = Table(rows, colWidths=[24 * mm, 24 * mm, 50 * mm, 25 * mm, 26 * mm, 25 * mm], repeatRows=1)
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), brand_primary),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#F8FAFC")),
        ("LINEABOVE", (0, -1), (-1, -1), 1, brand_accent),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("LINEBELOW", (0, 1), (-1, -2), 0.4, BORDER),
    ]))
    story.append(tbl)

    doc.build(story, onFirstPage=footer(app_name, company_name), onLaterPages=footer(app_name, company_name))
    buf.seek(0)
    return buf
