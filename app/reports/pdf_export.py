"""Generic tabular report PDF generator, reusing the same navy/gold
styling as invoices and payslips (app/pdf/common.py) so an accountant
downloading a Trial Balance or Balance Sheet gets a document that looks
like it belongs to the same product, not a bare data dump.

Deliberately generic (headers/rows/totals as plain strings the caller
has already formatted) rather than one bespoke module per report --
the four accounting reports share the same "title + optional subtitle
+ one table + optional totals row" shape, so a single function covers
all of them."""
import io
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

from app.pdf.common import (
    NAVY_900, GOLD_400, BORDER, MUTED,
    STYLE_TITLE, STYLE_BRAND, STYLE_MUTED, STYLE_BODY,
    new_document, footer,
)


def _cell_style(font_name, font_size, text_color, align):
    return ParagraphStyle(
        f"Cell_{font_name}_{font_size}_{align}",
        parent=STYLE_BODY,
        fontName=font_name,
        fontSize=font_size,
        leading=font_size + 2.5,
        textColor=text_color,
        alignment=align,
    )


def generate_report_pdf(title, subtitle, headers, rows, totals_row=None,
                         org_name=None, app_name="Acquiral", company_name="Admiral Sentinel",
                         orientation=None):
    """title: e.g. 'Trial Balance'. subtitle: e.g. 'As of 30 Sep 2026'.
    org_name: organisation name shown in the report heading (falls back to app_name).
    headers: list of column header strings. rows: list of lists of
    strings (already formatted -- this module does no number formatting
    of its own, so amounts/dates arrive exactly as shown on screen).
    totals_row: optional list of strings, rendered bold with a rule
    above it, same column count as headers.
    orientation: 'landscape', 'portrait', or None (auto-landscape when 7+ columns)."""
    buf = io.BytesIO()
    heading_brand = org_name or app_name
    ori = (orientation or "").strip().lower()
    if ori == "landscape":
        landscape_mode = True
    elif ori == "portrait":
        landscape_mode = False
    else:
        landscape_mode = len(headers) >= 7

    doc = new_document(buf, title=f"{title} — {heading_brand}", landscape_mode=landscape_mode)

    story = []

    header_table = Table(
        [[Paragraph(f'<font color="#D4A017">●</font> {escape(str(heading_brand))}', STYLE_BRAND),
          Paragraph(escape(str(title).upper()), STYLE_TITLE)]],
        colWidths=[doc.width * 0.52, doc.width * 0.48],
    )
    header_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (1, 0), (1, 0), "RIGHT"),
    ]))
    story.append(header_table)
    if subtitle:
        story.append(Paragraph(escape(str(subtitle)), STYLE_MUTED))
    story.append(Spacer(1, 12))

    raw_rows = [headers] + list(rows)
    if totals_row:
        raw_rows.append(totals_row)

    n_cols = len(headers)
    # Compute proportional column widths fitted strictly inside doc.width so wide tables never overflow.
    weights = []
    for c in range(n_cols):
        max_len = max((len(str(r[c])) for r in raw_rows if c < len(r)), default=6)
        weights.append(max(7, min(max_len + 2, 28)))
    total_w = sum(weights) or 1
    col_widths = [doc.width * (w / total_w) for w in weights]

    font_size = 7.5 if n_cols >= 8 else (8.0 if n_cols >= 6 else 8.5)
    hdr_left = _cell_style("Helvetica-Bold", font_size, colors.white, 0)
    hdr_right = _cell_style("Helvetica-Bold", font_size, colors.white, 2)
    body_left = _cell_style("Helvetica", font_size, colors.HexColor("#16233B"), 0)
    body_right = _cell_style("Helvetica", font_size, colors.HexColor("#16233B"), 2)
    tot_left = _cell_style("Helvetica-Bold", font_size, colors.HexColor("#16233B"), 0)
    tot_right = _cell_style("Helvetica-Bold", font_size, colors.HexColor("#16233B"), 2)

    body_rows = []
    for r_idx, row in enumerate(raw_rows):
        is_hdr = (r_idx == 0)
        is_tot = bool(totals_row) and (r_idx == len(raw_rows) - 1)
        styled_row = []
        for c_idx in range(n_cols):
            val = "" if c_idx >= len(row) or row[c_idx] is None else str(row[c_idx])
            is_left = (c_idx == 0)
            if is_hdr:
                st = hdr_left if is_left else hdr_right
            elif is_tot:
                st = tot_left if is_left else tot_right
            else:
                st = body_left if is_left else body_right
            styled_row.append(Paragraph(escape(val), st))
        body_rows.append(styled_row)

    table = Table(body_rows, colWidths=col_widths, repeatRows=1, hAlign="LEFT")
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), NAVY_900),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, NAVY_900),
        ("LINEBELOW", (0, 1), (-1, -2 if totals_row else -1), 0.4, BORDER),
    ]
    if totals_row:
        style += [
            ("LINEABOVE", (0, -1), (-1, -1), 1, GOLD_400),
            ("TOPPADDING", (0, -1), (-1, -1), 7),
        ]
    table.setStyle(TableStyle(style))
    story.append(table)

    doc.build(story, onFirstPage=footer(app_name, company_name), onLaterPages=footer(app_name, company_name))
    buf.seek(0)
    return buf
