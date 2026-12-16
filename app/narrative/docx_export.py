"""Executive-grade Microsoft Word (.docx) generator for Acquiral's Financial &
Narrative Report Studio (Organisation plan feature).

Every element — cover page, branded tables, KPI summary strip, narrative
paragraphs, financial statements, headers/footers, and sign-off block — uses
native Word OpenXML so subscribers can freely edit wording, add comments,
attach appendices, and polish their final copy in Microsoft Word, Google Docs,
or LibreOffice Writer.
"""
from __future__ import annotations

import io
import os
from datetime import datetime
from typing import Any

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

from flask import current_app
from app.branding import logo_path
from app.narrative.service import report_type_meta, section_schema


def _hex_to_rgb(hex_str: str, fallback: tuple[int, int, int] = (8, 27, 52)) -> RGBColor:
    h = (hex_str or "").strip().lstrip("#")
    if len(h) == 6:
        try:
            return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
        except ValueError:
            pass
    return RGBColor(*fallback)


def _clean_hex(hex_str: str, fallback: str = "081B34") -> str:
    h = (hex_str or "").strip().lstrip("#").upper()
    if len(h) == 6 and all(c in "0123456789ABCDEF" for c in h):
        return h
    return fallback


def _set_cell_shading(cell, fill_hex: str):
    tcPr = cell._tc.get_or_add_tcPr()
    for child in list(tcPr):
        if child.tag == qn("w:shd"):
            tcPr.remove(child)
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{_clean_hex(fill_hex)}"/>')
    tcPr.append(shd)


def _set_cell_margins(cell, top: int = 80, bottom: int = 80, left: int = 120, right: int = 120):
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        node = OxmlElement(f"w:{side}")
        node.set(qn("w:w"), str(val))
        node.set(qn("w:type"), "dxa")
        tcMar.append(node)
    tcPr.append(tcMar)


def _set_table_borders(table, color: str = "D9E2EC", inside_h: str = "E6ECF2"):
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'  <w:top w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'  <w:bottom w:val="single" w:sz="8" w:space="0" w:color="{color}"/>'
        f'  <w:left w:val="none"/>'
        f'  <w:right w:val="none"/>'
        f'  <w:insideH w:val="single" w:sz="4" w:space="0" w:color="{inside_h}"/>'
        f'  <w:insideV w:val="none"/>'
        f'</w:tblBorders>'
    )
    tblPr.append(borders)


def _set_box_borders(table, color: str = "D9E2EC"):
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'  <w:top w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'  <w:bottom w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'  <w:left w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'  <w:right w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'  <w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color}"/>'
        f'  <w:insideV w:val="single" w:sz="4" w:space="0" w:color="{color}"/>'
        f'</w:tblBorders>'
    )
    tblPr.append(borders)


def _set_paragraph_bottom_border(paragraph, color_hex: str, size: int = 12):
    pPr = paragraph._p.get_or_add_pPr()
    pBdr = parse_xml(
        f'<w:pBdr {nsdecls("w")}>'
        f'  <w:bottom w:val="single" w:sz="{size}" w:space="4" w:color="{_clean_hex(color_hex)}"/>'
        f'</w:pBdr>'
    )
    pPr.append(pBdr)


def _add_page_number_field(run, field_name: str = "PAGE"):
    fldChar1 = parse_xml(r'<w:fldChar %s w:fldCharType="begin"/>' % nsdecls("w"))
    instrText = parse_xml(r'<w:instrText %s xml:space="preserve"> %s </w:instrText>' % (nsdecls("w"), field_name))
    fldChar2 = parse_xml(r'<w:fldChar %s w:fldCharType="separate"/>' % nsdecls("w"))
    fldChar3 = parse_xml(r'<w:fldChar %s w:fldCharType="end"/>' % nsdecls("w"))
    run._r.append(fldChar1)
    run._r.append(instrText)
    run._r.append(fldChar2)
    run._r.append(fldChar3)


def _prevent_row_split(row):
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:cantSplit"))


def _repeat_header_row(row):
    trPr = row._tr.get_or_add_trPr()
    trPr.append(OxmlElement("w:tblHeader"))


def _fmt_money(amount: float, sym: str) -> str:
    if amount is None:
        return "—"
    if amount < 0:
        return f"({sym}{abs(amount):,.2f})"
    return f"{sym}{amount:,.2f}"


def _fmt_pct(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val:+.1f}%"


def _add_section_heading(doc: Document, title: str, primary_rgb: RGBColor, accent_hex: str):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(16)
    p.paragraph_format.space_after = Pt(6)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(title)
    r.font.name = "Calibri"
    r.font.size = Pt(14)
    r.font.bold = True
    r.font.color.rgb = primary_rgb
    _set_paragraph_bottom_border(p, accent_hex, size=10)
    return p


def _add_subheading(doc: Document, title: str, primary_rgb: RGBColor):
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(11)
    p.paragraph_format.space_after = Pt(4)
    p.paragraph_format.keep_with_next = True
    r = p.add_run(title)
    r.font.name = "Calibri"
    r.font.size = Pt(11.5)
    r.font.bold = True
    r.font.color.rgb = primary_rgb
    return p


def _add_narrative_body(doc: Document, text: str | None, empty_placeholder: str):
    content = (text or "").strip()
    if not content:
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(6)
        r = p.add_run(empty_placeholder)
        r.font.name = "Calibri"
        r.font.size = Pt(10)
        r.font.italic = True
        r.font.color.rgb = RGBColor(110, 122, 138)
        return

    blocks = [b.strip() for b in content.replace("\r\n", "\n").split("\n\n") if b.strip()]
    for block in blocks:
        lines = [ln.strip() for ln in block.split("\n") if ln.strip()]
        is_bullet_block = all(ln.startswith(("- ", "• ", "* ")) for ln in lines)
        if is_bullet_block:
            for ln in lines:
                clean_ln = ln[2:].strip()
                p = doc.add_paragraph(style="List Bullet")
                p.paragraph_format.space_before = Pt(1)
                p.paragraph_format.space_after = Pt(3)
                p.paragraph_format.line_spacing = 1.15
                r = p.add_run(clean_ln)
                r.font.name = "Calibri"
                r.font.size = Pt(10.5)
                r.font.color.rgb = RGBColor(30, 41, 59)
        else:
            joined = " ".join(lines)
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(1)
            p.paragraph_format.space_after = Pt(6)
            p.paragraph_format.line_spacing = 1.18
            r = p.add_run(joined)
            r.font.name = "Calibri"
            r.font.size = Pt(10.5)
            r.font.color.rgb = RGBColor(30, 41, 59)


def _add_styled_table(
    doc: Document,
    headers: list[str],
    rows: list[list[str]],
    primary_hex: str,
    accent_soft_hex: str,
    right_align_cols: set[int] | None = None,
    bold_row_indices: set[int] | None = None,
    section_row_indices: set[int] | None = None,
    col_widths_inches: list[float] | None = None,
):
    right_align_cols = right_align_cols or set()
    bold_row_indices = bold_row_indices or set()
    section_row_indices = section_row_indices or set()

    tbl = doc.add_table(rows=1 + len(rows), cols=len(headers))
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_borders(tbl)

    # Header row
    hdr_row = tbl.rows[0]
    _repeat_header_row(hdr_row)
    _prevent_row_split(hdr_row)
    for idx, label in enumerate(headers):
        cell = hdr_row.cells[idx]
        if col_widths_inches and idx < len(col_widths_inches):
            cell.width = Inches(col_widths_inches[idx])
        _set_cell_shading(cell, primary_hex)
        _set_cell_margins(cell, top=90, bottom=90, left=100, right=100)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        p = cell.paragraphs[0]
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT if idx in right_align_cols else WD_ALIGN_PARAGRAPH.LEFT
        r = p.add_run(label)
        r.font.name = "Calibri"
        r.font.size = Pt(9.5)
        r.font.bold = True
        r.font.color.rgb = RGBColor(255, 255, 255)

    # Data rows
    for r_idx, row_vals in enumerate(rows):
        row = tbl.rows[r_idx + 1]
        _prevent_row_split(row)
        is_bold = r_idx in bold_row_indices
        is_section = r_idx in section_row_indices
        bg = None
        if is_section:
            bg = "EEF2F7"
        elif is_bold:
            bg = accent_soft_hex
        elif r_idx % 2 == 1:
            bg = "F8FAFC"

        for c_idx, val in enumerate(row_vals):
            cell = row.cells[c_idx]
            if col_widths_inches and c_idx < len(col_widths_inches):
                cell.width = Inches(col_widths_inches[c_idx])
            if bg:
                _set_cell_shading(cell, bg)
            _set_cell_margins(cell, top=65, bottom=65, left=100, right=100)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.alignment = WD_ALIGN_PARAGRAPH.RIGHT if c_idx in right_align_cols else WD_ALIGN_PARAGRAPH.LEFT
            r = p.add_run(str(val))
            r.font.name = "Calibri"
            r.font.size = Pt(9.2 if not is_bold else 9.5)
            r.font.bold = bool(is_bold or is_section)
            r.font.color.rgb = RGBColor(15, 23, 42) if (is_bold or is_section) else RGBColor(51, 65, 85)

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(0)
    spacer.paragraph_format.space_after = Pt(4)
    return tbl


def generate_narrative_docx(org, report, snap: dict[str, Any]) -> io.BytesIO:
    """Assemble and return an editable Microsoft Word (.docx) BytesIO buffer."""
    doc = Document()

    # Configure A4 page dimensions & clean margins
    section = doc.sections[0]
    section.page_width = Inches(8.27)
    section.page_height = Inches(11.69)
    section.top_margin = Inches(0.8)
    section.bottom_margin = Inches(0.8)
    section.left_margin = Inches(0.75)
    section.right_margin = Inches(0.75)
    section.different_first_page_header_footer = True

    # Base Normal style
    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Calibri"
    normal_style.font.size = Pt(10.5)
    normal_style.font.color.rgb = RGBColor(30, 41, 59)

    colors = org.effective_brand_colors if org else {
        "primary": "#081B34",
        "accent": "#D4A017",
        "accent_soft": "#FBF1DA",
    }
    primary_hex = _clean_hex(colors.get("primary"), "081B34")
    accent_hex = _clean_hex(colors.get("accent"), "D4A017")
    accent_soft_hex = _clean_hex(colors.get("accent_soft"), "FBF1DA")
    primary_rgb = _hex_to_rgb(primary_hex)
    accent_rgb = _hex_to_rgb(accent_hex, (212, 160, 23))

    is_sme = bool(org and org.is_sme)
    org_name = org.name if org else "Acquiral Organisation"
    sym = snap["currency_symbol"]
    cur = snap["currency_code"]
    type_meta = report_type_meta(report.report_type, org)
    period_str = f"{snap['period_start'].strftime('%d %B %Y')} – {snap['period_end'].strftime('%d %B %Y')}"

    # Running Header & Footer (Page 2 onwards)
    hdr_p = section.header.paragraphs[0]
    hdr_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    hdr_r = hdr_p.add_run(f"{org_name}  |  {report.title}")
    hdr_r.font.name = "Calibri"
    hdr_r.font.size = Pt(8.5)
    hdr_r.font.color.rgb = RGBColor(100, 116, 139)

    ftr_p = section.footer.paragraphs[0]
    ftr_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    ftr_left = ftr_p.add_run(f"Prepared with Acquiral  ·  {period_str}  ·  Page ")
    ftr_left.font.name = "Calibri"
    ftr_left.font.size = Pt(8.5)
    ftr_left.font.color.rgb = RGBColor(100, 116, 139)
    r_pg = ftr_p.add_run()
    r_pg.font.name = "Calibri"
    r_pg.font.size = Pt(8.5)
    r_pg.font.color.rgb = RGBColor(100, 116, 139)
    _add_page_number_field(r_pg, "PAGE")
    ftr_mid = ftr_p.add_run(" of ")
    ftr_mid.font.name = "Calibri"
    ftr_mid.font.size = Pt(8.5)
    ftr_mid.font.color.rgb = RGBColor(100, 116, 139)
    r_num = ftr_p.add_run()
    r_num.font.name = "Calibri"
    r_num.font.size = Pt(8.5)
    r_num.font.color.rgb = RGBColor(100, 116, 139)
    _add_page_number_field(r_num, "NUMPAGES")

    # =====================================================================
    # PAGE 1: BRANDED COVER PAGE
    # =====================================================================
    # Top accent colour bar table
    bar_tbl = doc.add_table(rows=1, cols=2)
    bar_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    bar_tbl.autofit = False
    bar_tbl.rows[0].cells[0].width = Inches(5.4)
    bar_tbl.rows[0].cells[1].width = Inches(1.37)
    _set_cell_shading(bar_tbl.rows[0].cells[0], primary_hex)
    _set_cell_shading(bar_tbl.rows[0].cells[1], accent_hex)
    for c in bar_tbl.rows[0].cells:
        _set_cell_margins(c, top=40, bottom=40, left=0, right=0)
        c.paragraphs[0].paragraph_format.space_before = Pt(0)
        c.paragraphs[0].paragraph_format.space_after = Pt(0)

    sp1 = doc.add_paragraph()
    sp1.paragraph_format.space_before = Pt(22)
    sp1.paragraph_format.space_after = Pt(8)

    # Custom organisation logo if uploaded
    lpath = None
    if org and org.brand_logo_filename:
        try:
            lpath = logo_path(current_app._get_current_object(), org.id, org.brand_logo_filename)
        except Exception:
            lpath = None
    if lpath and os.path.isfile(lpath):
        try:
            p_logo = doc.add_paragraph()
            p_logo.paragraph_format.space_after = Pt(14)
            p_logo.add_run().add_picture(lpath, width=Inches(1.85))
        except Exception:
            pass

    # Organisation name + tagline
    p_org = doc.add_paragraph()
    p_org.paragraph_format.space_after = Pt(2)
    r_org = p_org.add_run(org_name.upper())
    r_org.font.name = "Calibri"
    r_org.font.size = Pt(12)
    r_org.font.bold = True
    r_org.font.color.rgb = accent_rgb

    if org and org.brand_tagline:
        p_tag = doc.add_paragraph()
        p_tag.paragraph_format.space_after = Pt(18)
        r_tag = p_tag.add_run(org.brand_tagline)
        r_tag.font.name = "Calibri"
        r_tag.font.size = Pt(9.5)
        r_tag.font.italic = True
        r_tag.font.color.rgb = RGBColor(100, 116, 139)

    # Status pill
    status_label = {
        "draft": "WORKING DRAFT — EDITABLE COPY",
        "in_review": "UNDER MANAGEMENT / BOARD REVIEW",
        "finalized": "FINAL APPROVED REPORT",
    }.get((report.status or "draft").lower(), "WORKING DRAFT")
    p_stat = doc.add_paragraph()
    p_stat.paragraph_format.space_before = Pt(14)
    p_stat.paragraph_format.space_after = Pt(8)
    r_stat = p_stat.add_run(f"  {status_label}  ")
    r_stat.font.name = "Calibri"
    r_stat.font.size = Pt(9)
    r_stat.font.bold = True
    r_stat.font.color.rgb = primary_rgb

    # Main Cover Title
    p_title = doc.add_paragraph()
    p_title.paragraph_format.space_before = Pt(4)
    p_title.paragraph_format.space_after = Pt(8)
    r_title = p_title.add_run(report.title)
    r_title.font.name = "Calibri"
    r_title.font.size = Pt(26)
    r_title.font.bold = True
    r_title.font.color.rgb = primary_rgb

    # Subtitle (Report Type)
    p_sub = doc.add_paragraph()
    p_sub.paragraph_format.space_after = Pt(22)
    r_sub = p_sub.add_run(type_meta["label"])
    r_sub.font.name = "Calibri"
    r_sub.font.size = Pt(13)
    r_sub.font.color.rgb = RGBColor(71, 85, 105)
    _set_paragraph_bottom_border(p_sub, accent_hex, size=14)

    # Cover Metadata Box
    meta_rows = [
        ("Reporting Period", period_str),
        ("Report Scope", snap["scope_label"]),
        ("Prepared For", report.audience or type_meta["default_audience"]),
        ("Organisation Mode", "SME / Commercial Business" if is_sme else "NGO / Charity"),
        ("Reporting Currency", f"{cur} ({sym})"),
        ("Generated Date", datetime.utcnow().strftime("%d %B %Y")),
    ]
    if org and org.charity_number:
        meta_rows.append(("Charity / Reg. Number", org.charity_number))
    if report.prepared_by:
        prep = report.prepared_by + (f" ({report.prepared_title})" if report.prepared_title else "")
        meta_rows.append(("Prepared By", prep))

    meta_tbl = doc.add_table(rows=len(meta_rows), cols=2)
    meta_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    meta_tbl.autofit = False
    _set_box_borders(meta_tbl, color="CBD5E1")
    for idx, (k, v) in enumerate(meta_rows):
        row = meta_tbl.rows[idx]
        _prevent_row_split(row)
        c0, c1 = row.cells[0], row.cells[1]
        c0.width = Inches(2.1)
        c1.width = Inches(4.67)
        _set_cell_shading(c0, "F1F5F9")
        _set_cell_shading(c1, "FFFFFF")
        _set_cell_margins(c0, top=80, bottom=80, left=130, right=100)
        _set_cell_margins(c1, top=80, bottom=80, left=130, right=100)
        p0 = c0.paragraphs[0]
        p0.paragraph_format.space_after = Pt(0)
        r0 = p0.add_run(k)
        r0.font.name = "Calibri"
        r0.font.size = Pt(9.5)
        r0.font.bold = True
        r0.font.color.rgb = primary_rgb
        p1 = c1.paragraphs[0]
        p1.paragraph_format.space_after = Pt(0)
        r1 = p1.add_run(v)
        r1.font.name = "Calibri"
        r1.font.size = Pt(10)
        r1.font.color.rgb = RGBColor(30, 41, 59)

    p_note = doc.add_paragraph()
    p_note.paragraph_format.space_before = Pt(28)
    r_note = p_note.add_run(
        "Ledger Verification Note: All financial tables in this document were compiled directly from "
        f"{org_name}'s double-entry General Ledger in Acquiral. Narrative commentary is fully editable "
        "in Microsoft Word prior to final circulation and sign-off."
    )
    r_note.font.name = "Calibri"
    r_note.font.size = Pt(9)
    r_note.font.italic = True
    r_note.font.color.rgb = RGBColor(100, 116, 139)

    doc.add_page_break()

    # =====================================================================
    # PAGE 2+: FINANCIAL HIGHLIGHTS CALLOUT STRIP
    # =====================================================================
    kpi_cards = [
        ("TOTAL REVENUE" if is_sme else "TOTAL INCOME & GRANTS", _fmt_money(snap["total_income"], sym),
         f"Prior Yr: {_fmt_money(snap['prior_total_income'], sym)}" if snap["prior_total_income"] else cur),
        ("TOTAL EXPENSES" if is_sme else "TOTAL EXPENDITURE", _fmt_money(snap["total_expense"], sym),
         f"Prior Yr: {_fmt_money(snap['prior_total_expense'], sym)}" if snap["prior_total_expense"] else cur),
        ("NET PROFIT / (LOSS)" if is_sme else "NET SURPLUS / (DEFICIT)", _fmt_money(snap["net_result"], sym),
         f"Margin: {snap['margin_pct']:.1f}%" if snap["margin_pct"] is not None else "Period Result"),
        ("CLOSING CASH & BANK", _fmt_money(snap["cash_flow"]["closing_cash"], sym),
         f"As of {snap['period_end'].strftime('%d %b %Y')}"),
    ]
    kpi_tbl = doc.add_table(rows=1, cols=4)
    kpi_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    kpi_tbl.autofit = False
    _set_box_borders(kpi_tbl, color="CBD5E1")
    _prevent_row_split(kpi_tbl.rows[0])
    for idx, (lbl, val, sub) in enumerate(kpi_cards):
        cell = kpi_tbl.rows[0].cells[idx]
        cell.width = Inches(1.69)
        _set_cell_shading(cell, accent_soft_hex if idx == 2 else "F8FAFC")
        _set_cell_margins(cell, top=100, bottom=100, left=90, right=90)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(2)
        rl = p.add_run(lbl + "\n")
        rl.font.name = "Calibri"
        rl.font.size = Pt(7.5)
        rl.font.bold = True
        rl.font.color.rgb = RGBColor(100, 116, 139)
        rv = p.add_run(val + "\n")
        rv.font.name = "Calibri"
        rv.font.size = Pt(11.5)
        rv.font.bold = True
        rv.font.color.rgb = primary_rgb
        rs = p.add_run(sub)
        rs.font.name = "Calibri"
        rs.font.size = Pt(7.8)
        rs.font.color.rgb = RGBColor(100, 116, 139)

    schema = {s["key"]: s for s in section_schema(is_sme)}

    # ---- SECTION 1: EXECUTIVE SUMMARY ----
    _add_section_heading(doc, schema["executive_summary"]["title"], primary_rgb, accent_hex)
    _add_narrative_body(
        doc,
        report.executive_summary,
        "[Add executive summary narrative here before final circulation.]",
    )

    # ---- SECTION 2: ACTIVITIES & ACHIEVEMENTS + KPIs ----
    _add_section_heading(doc, schema["activities_achievements"]["title"], primary_rgb, accent_hex)
    _add_narrative_body(
        doc,
        report.activities_achievements,
        "[Add key activities, milestones, client deliverables, or beneficiary impact details here.]",
    )
    if report.kpis:
        _add_subheading(
            doc,
            "Key Operational Indicators (KPIs)" if is_sme else "Key Programme & Impact Indicators (KPIs)",
            primary_rgb,
        )
        kpi_rows = [[k["label"], k["target"] or "—", k["actual"] or "—", k["notes"] or "—"] for k in report.kpis]
        _add_styled_table(
            doc,
            headers=["Indicator / Metric", "Target", "Actual", "Notes / Verification"],
            rows=kpi_rows,
            primary_hex=primary_hex,
            accent_soft_hex=accent_soft_hex,
            right_align_cols={1, 2},
            col_widths_inches=[2.35, 0.95, 0.95, 2.52],
        )

    # ---- SECTION 3: FINANCIAL PERFORMANCE & LEDGER STATEMENTS ----
    _add_section_heading(doc, schema["financial_commentary"]["title"], primary_rgb, accent_hex)
    _add_narrative_body(
        doc,
        report.financial_commentary,
        "[Add financial variance commentary and budget utilisation notes here.]",
    )

    # 3A: Income Statement / Profit & Loss
    if report.include_income_statement:
        stmt_title = (
            f"Profit & Loss Statement ({cur}) — {period_str}"
            if is_sme
            else f"Statement of Income & Expenditure ({cur}) — {period_str}"
        )
        _add_subheading(doc, stmt_title, primary_rgb)
        rows = []
        bold_idx, sec_idx = set(), set()

        sec_idx.add(len(rows))
        rows.append(["REVENUE / INCOME" if is_sme else "INCOME & GRANTS", "", "", "", ""])
        if snap["income_rows"]:
            for r in snap["income_rows"]:
                rows.append([
                    f"{r['code']} — {r['name']}",
                    _fmt_money(r["current"], sym),
                    _fmt_money(r["prior"], sym),
                    _fmt_money(r["variance"], sym),
                    _fmt_pct(r["variance_pct"]),
                ])
        else:
            rows.append(["No income entries posted in this period", _fmt_money(0, sym), _fmt_money(0, sym), "—", "—"])
        bold_idx.add(len(rows))
        rows.append([
            "Total Revenue" if is_sme else "Total Income",
            _fmt_money(snap["total_income"], sym),
            _fmt_money(snap["prior_total_income"], sym),
            _fmt_money(snap["income_variance"], sym),
            _fmt_pct(snap["income_variance_pct"]),
        ])

        sec_idx.add(len(rows))
        rows.append(["OPERATING EXPENSES" if is_sme else "EXPENDITURE", "", "", "", ""])
        if snap["expense_rows"]:
            for r in snap["expense_rows"]:
                rows.append([
                    f"{r['code']} — {r['name']}",
                    _fmt_money(r["current"], sym),
                    _fmt_money(r["prior"], sym),
                    _fmt_money(r["variance"], sym),
                    _fmt_pct(r["variance_pct"]),
                ])
        else:
            rows.append(["No expense entries posted in this period", _fmt_money(0, sym), _fmt_money(0, sym), "—", "—"])
        bold_idx.add(len(rows))
        rows.append([
            "Total Expenses" if is_sme else "Total Expenditure",
            _fmt_money(snap["total_expense"], sym),
            _fmt_money(snap["prior_total_expense"], sym),
            _fmt_money(snap["expense_variance"], sym),
            _fmt_pct(snap["expense_variance_pct"]),
        ])

        bold_idx.add(len(rows))
        rows.append([
            "NET PROFIT / (LOSS)" if is_sme else "NET SURPLUS / (DEFICIT)",
            _fmt_money(snap["net_result"], sym),
            _fmt_money(snap["prior_net_result"], sym),
            _fmt_money(round(snap["net_result"] - snap["prior_net_result"], 2), sym),
            "—",
        ])

        _add_styled_table(
            doc,
            headers=["Account", "Current Period", "Prior Year", "Variance", "Var %"],
            rows=rows,
            primary_hex=primary_hex,
            accent_soft_hex=accent_soft_hex,
            right_align_cols={1, 2, 3, 4},
            bold_row_indices=bold_idx,
            section_row_indices=sec_idx,
            col_widths_inches=[2.65, 1.15, 1.15, 1.05, 0.77],
        )

    # 3B: Budget vs Actual — Projects / Funders (NGO) or Jobs / Cost Centres (SME)
    if report.include_project_summary and snap["project_rows"]:
        proj_title = (
            f"Job & Cost Centre Budget vs. Actual ({cur})"
            if is_sme
            else f"Grant & Project Budget vs. Actual Utilisation ({cur})"
        )
        _add_subheading(doc, proj_title, primary_rgb)
        p_rows = []
        for pr in snap["project_rows"]:
            name_cell = pr["name"] if is_sme else f"{pr['name']}\n({pr['funder_name']})"
            u_str = f"{pr['utilisation_pct']:.1f}%" if pr["utilisation_pct"] is not None else "—"
            p_rows.append([
                name_cell,
                _fmt_money(pr["budget"], sym),
                _fmt_money(pr["period_expense"], sym),
                _fmt_money(pr["cum_spent"], sym),
                _fmt_money(pr["available"], sym),
                u_str,
            ])
        total_u = (
            f"{(snap['total_project_spent'] / snap['total_project_budget']) * 100.0:.1f}%"
            if snap["total_project_budget"] > 0
            else "—"
        )
        bold_p = {len(p_rows)}
        p_rows.append([
            "Total Tracked",
            _fmt_money(snap["total_project_budget"], sym),
            _fmt_money(sum(pr["period_expense"] for pr in snap["project_rows"]), sym),
            _fmt_money(snap["total_project_spent"], sym),
            _fmt_money(snap["total_project_available"], sym),
            total_u,
        ])
        _add_styled_table(
            doc,
            headers=[
                "Job / Cost Centre" if is_sme else "Project / Funder",
                "Budget",
                "Period Spend",
                "Cumul. Spend",
                "Available",
                "Util. %",
            ],
            rows=p_rows,
            primary_hex=primary_hex,
            accent_soft_hex=accent_soft_hex,
            right_align_cols={1, 2, 3, 4, 5},
            bold_row_indices=bold_p,
            col_widths_inches=[2.05, 1.0, 0.98, 1.0, 1.0, 0.74],
        )

    # 3C: Balance Sheet (Statement of Financial Position)
    if report.include_balance_sheet:
        bs = snap["balance_sheet"]
        _add_subheading(
            doc,
            f"Statement of Financial Position / Balance Sheet ({cur}) — As of {snap['period_end'].strftime('%d %B %Y')}",
            primary_rgb,
        )
        bs_rows = []
        bs_bold, bs_sec = set(), set()

        bs_sec.add(len(bs_rows))
        bs_rows.append(["ASSETS", ""])
        for a in bs["assets"]:
            bs_rows.append([f"{a['code']} — {a['name']}", _fmt_money(a["amount"], sym)])
        bs_bold.add(len(bs_rows))
        bs_rows.append(["Total Assets", _fmt_money(bs["total_assets"], sym)])

        bs_sec.add(len(bs_rows))
        bs_rows.append(["LIABILITIES", ""])
        if bs["liabilities"]:
            for l in bs["liabilities"]:
                bs_rows.append([f"{l['code']} — {l['name']}", _fmt_money(l["amount"], sym)])
        else:
            bs_rows.append(["No liabilities recorded as of period end", _fmt_money(0, sym)])
        bs_bold.add(len(bs_rows))
        bs_rows.append(["Total Liabilities", _fmt_money(bs["total_liabilities"], sym)])

        bs_sec.add(len(bs_rows))
        bs_rows.append(["EQUITY & RETAINED EARNINGS" if is_sme else "FUNDS & RESERVES", ""])
        for e in bs["equity"]:
            bs_rows.append([f"{e['code']} — {e['name']}", _fmt_money(e["amount"], sym)])
        bs_rows.append([
            "Retained Earnings / Cumulative Profit" if is_sme else "Cumulative Surplus / (Deficit)",
            _fmt_money(bs["retained_surplus"], sym),
        ])
        bs_bold.add(len(bs_rows))
        bs_rows.append([
            "Total Equity" if is_sme else "Total Funds & Reserves",
            _fmt_money(bs["total_equity"], sym),
        ])
        bs_bold.add(len(bs_rows))
        bs_rows.append([
            "Total Liabilities & Equity" if is_sme else "Total Liabilities & Funds",
            _fmt_money(round(bs["total_liabilities"] + bs["total_equity"], 2), sym),
        ])

        _add_styled_table(
            doc,
            headers=["Account / Classification", f"Balance ({cur})"],
            rows=bs_rows,
            primary_hex=primary_hex,
            accent_soft_hex=accent_soft_hex,
            right_align_cols={1},
            bold_row_indices=bs_bold,
            section_row_indices=bs_sec,
            col_widths_inches=[4.85, 1.92],
        )

    # 3D: Cash Flow Summary (Direct Method)
    if report.include_cash_flow:
        cf = snap["cash_flow"]
        _add_subheading(doc, f"Statement of Cash Flows — Direct Method ({cur}) — {period_str}", primary_rgb)
        cf_rows = []
        cf_bold, cf_sec = set(), set()

        cf_sec.add(len(cf_rows))
        cf_rows.append(["OPERATING ACTIVITIES", ""])
        for lbl, val in cf["operating_rows"]:
            cf_rows.append([f"  {lbl}", _fmt_money(val, sym)])
        cf_bold.add(len(cf_rows))
        cf_rows.append(["Net Cash from Operating Activities", _fmt_money(cf["net_operating"], sym)])

        if cf["investing_rows"]:
            cf_sec.add(len(cf_rows))
            cf_rows.append(["INVESTING ACTIVITIES", ""])
            for lbl, val in cf["investing_rows"]:
                cf_rows.append([f"  {lbl}", _fmt_money(val, sym)])
            cf_bold.add(len(cf_rows))
            cf_rows.append(["Net Cash from Investing Activities", _fmt_money(cf["net_investing"], sym)])

        if cf["financing_rows"]:
            cf_sec.add(len(cf_rows))
            cf_rows.append(["FINANCING ACTIVITIES", ""])
            for lbl, val in cf["financing_rows"]:
                cf_rows.append([f"  {lbl}", _fmt_money(val, sym)])
            cf_bold.add(len(cf_rows))
            cf_rows.append(["Net Cash from Financing Activities", _fmt_money(cf["net_financing"], sym)])

        cf_rows.append(["Net Increase / (Decrease) in Cash", _fmt_money(cf["net_change"], sym)])
        cf_rows.append(["Opening Cash & Bank Balance", _fmt_money(cf["opening_cash"], sym)])
        cf_bold.add(len(cf_rows))
        cf_rows.append(["Closing Cash & Bank Balance", _fmt_money(cf["closing_cash"], sym)])

        _add_styled_table(
            doc,
            headers=["Cash Flow Category", f"Amount ({cur})"],
            rows=cf_rows,
            primary_hex=primary_hex,
            accent_soft_hex=accent_soft_hex,
            right_align_cols={1},
            bold_row_indices=cf_bold,
            section_row_indices=cf_sec,
            col_widths_inches=[4.85, 1.92],
        )

    # ---- SECTION 4: CHALLENGES, RISKS & MITIGATIONS ----
    _add_section_heading(doc, schema["challenges_risks"]["title"], primary_rgb, accent_hex)
    _add_narrative_body(
        doc,
        report.challenges_risks,
        "[Document key operational, financial, or compliance risks and mitigation actions here.]",
    )

    # ---- SECTION 5: GOVERNANCE & COMPLIANCE ----
    _add_section_heading(doc, schema["governance_compliance"]["title"], primary_rgb, accent_hex)
    _add_narrative_body(
        doc,
        report.governance_compliance,
        "[Confirm internal controls, statutory filings, and audit readiness here.]",
    )

    # ---- SECTION 6: OUTLOOK & NEXT STEPS ----
    _add_section_heading(doc, schema["outlook_next_steps"]["title"], primary_rgb, accent_hex)
    _add_narrative_body(
        doc,
        report.outlook_next_steps,
        "[Outline priorities, targets, and planned milestones for the upcoming period here.]",
    )

    # =====================================================================
    # DECLARATION & SIGN-OFF BLOCK
    # =====================================================================
    _add_section_heading(doc, "7. Declaration & Sign-Off", primary_rgb, accent_hex)
    p_decl = doc.add_paragraph()
    p_decl.paragraph_format.space_after = Pt(10)
    r_decl = p_decl.add_run(
        f"We confirm that the financial figures reported herein agree with the underlying accounting records of "
        f"{org_name} for the period {period_str}, and that the accompanying narrative fairly reflects our activities and position."
    )
    r_decl.font.name = "Calibri"
    r_decl.font.size = Pt(10)
    r_decl.font.color.rgb = RGBColor(51, 65, 85)

    sig_tbl = doc.add_table(rows=1, cols=2)
    sig_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    sig_tbl.autofit = False
    _set_box_borders(sig_tbl, color="CBD5E1")
    _prevent_row_split(sig_tbl.rows[0])

    signers = [
        ("PREPARED BY", report.prepared_by or "__________________________", report.prepared_title or ("Finance & Grants Officer" if not is_sme else "Finance Manager")),
        ("APPROVED BY", report.approved_by or "__________________________", report.approved_title or ("Executive Director / Trustee" if not is_sme else "Managing Director")),
    ]
    for idx, (heading, name, role) in enumerate(signers):
        cell = sig_tbl.rows[0].cells[idx]
        cell.width = Inches(3.38)
        _set_cell_shading(cell, "F8FAFC")
        _set_cell_margins(cell, top=110, bottom=110, left=130, right=130)
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = 1.35
        r_h = p.add_run(heading + "\n")
        r_h.font.name = "Calibri"
        r_h.font.size = Pt(8.5)
        r_h.font.bold = True
        r_h.font.color.rgb = primary_rgb
        r_n = p.add_run(f"Name: {name}\nTitle: {role}\n\nSignature: ________________________\nDate: ____________________________")
        r_n.font.name = "Calibri"
        r_n.font.size = Pt(9.5)
        r_n.font.color.rgb = RGBColor(30, 41, 59)

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
