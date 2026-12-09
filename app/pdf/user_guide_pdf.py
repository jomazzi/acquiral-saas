"""Generates the official illustrated Acquiral User Guide & Instruction Manual PDF
(with cover page, table of contents, step-by-step instructions, pro tips, and framed
high-resolution screenshots of each functional area)."""
import io
import os
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Image, KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle,
)

from app.guide_content import GUIDE_CHAPTERS
from app.pdf.common import BORDER, GOLD_400, MUTED, NAVY_800, NAVY_900

GOLD_100 = colors.HexColor("#FBF1DA")
BG_LIGHT = colors.HexColor("#F4F7FA")
INK = colors.HexColor("#16233B")


def _build_styles():
    base = getSampleStyleSheet()
    return {
        "cover_kicker": ParagraphStyle(
            "CoverKicker", parent=base["Normal"], fontName="Helvetica-Bold",
            fontSize=10, textColor=GOLD_400, spaceAfter=6,
        ),
        "cover_title": ParagraphStyle(
            "CoverTitle", parent=base["Title"], fontName="Helvetica-Bold",
            fontSize=28, leading=34, textColor=colors.white, alignment=0, spaceAfter=10,
        ),
        "cover_sub": ParagraphStyle(
            "CoverSub", parent=base["Normal"], fontName="Helvetica",
            fontSize=12, leading=18, textColor=colors.HexColor("#DCE4F0"), spaceAfter=6,
        ),
        "toc_title": ParagraphStyle(
            "TocTitle", parent=base["Heading1"], fontName="Helvetica-Bold",
            fontSize=16, textColor=NAVY_900, spaceAfter=10,
        ),
        "eyebrow": ParagraphStyle(
            "ChEyebrow", parent=base["Normal"], fontName="Helvetica-Bold",
            fontSize=8.5, textColor=colors.HexColor("#B8860B"), spaceAfter=2,
        ),
        "ch_title": ParagraphStyle(
            "ChTitle", parent=base["Heading1"], fontName="Helvetica-Bold",
            fontSize=15, leading=19, textColor=NAVY_900, spaceAfter=6,
        ),
        "summary": ParagraphStyle(
            "ChSummary", parent=base["Normal"], fontName="Helvetica",
            fontSize=10, leading=14.5, textColor=INK, spaceAfter=8,
        ),
        "step": ParagraphStyle(
            "ChStep", parent=base["Normal"], fontName="Helvetica",
            fontSize=9.5, leading=13.5, textColor=INK, leftIndent=12, firstLineIndent=-12, spaceAfter=4,
        ),
        "tip": ParagraphStyle(
            "ChTip", parent=base["Normal"], fontName="Helvetica",
            fontSize=9, leading=13, textColor=NAVY_900,
        ),
        "caption": ParagraphStyle(
            "ChCaption", parent=base["Normal"], fontName="Helvetica-Oblique",
            fontSize=8.5, leading=11.5, textColor=MUTED, alignment=1, spaceBefore=3, spaceAfter=10,
        ),
        "toc_item": ParagraphStyle(
            "TocItem", parent=base["Normal"], fontName="Helvetica",
            fontSize=10, leading=15, textColor=INK,
        ),
    }


def _framed_screenshot(img_path, caption_text, doc_width, styles):
    """Returns a framed screenshot + caption flowable that fits cleanly inside A4 margins."""
    if not img_path or not os.path.isfile(img_path):
        return None
    max_w = doc_width - 4 * mm
    # Screenshots are 1280x800 (16:10 aspect ratio)
    img_w = max_w
    img_h = img_w * (800.0 / 1280.0)
    if img_h > 106 * mm:
        img_h = 106 * mm
        img_w = img_h * (1280.0 / 800.0)

    img = Image(img_path, width=img_w, height=img_h)
    frame = Table([[img]], colWidths=[img_w + 2 * mm])
    frame.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.75, BORDER),
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
        ("TOPPADDING", (0, 0), (-1, -1), 1 * mm),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1 * mm),
        ("LEFTPADDING", (0, 0), (-1, -1), 1 * mm),
        ("RIGHTPADDING", (0, 0), (-1, -1), 1 * mm),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
    ]))
    return KeepTogether([frame, Paragraph(escape(caption_text), styles["caption"])])


def generate_user_guide_pdf(static_guide_dir, app_name="Acquiral", company_name="Admiral Sentinel"):
    """Generates the full illustrated Acquiral User Guide PDF and returns a BytesIO buffer."""
    buf = io.BytesIO()
    margin = 16 * mm
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=16 * mm,
        bottomMargin=18 * mm,
        title=f"{app_name} — Official User Guide & Instruction Manual",
        author=company_name,
    )
    st = _build_styles()
    story = []

    # ---- Cover Page Banner ----
    cover_inner = [
        [Paragraph("OFFICIAL INSTRUCTION MANUAL &amp; USER GUIDE", st["cover_kicker"])],
        [Paragraph(f"{escape(app_name)} Cloud Accounting,<br/>Payroll &amp; Governance", st["cover_title"])],
        [Paragraph(
            "Complete illustrated step-by-step guide for SMEs / Businesses and NGOs / Charities "
            "operating in Nigeria (NGN) and the United Kingdom (GBP).",
            st["cover_sub"],
        )],
    ]
    cover_box = Table(cover_inner, colWidths=[doc.width])
    cover_box.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), NAVY_900),
        ("TOPPADDING", (0, 0), (-1, 0), 22 * mm),
        ("BOTTOMPADDING", (0, -1), (-1, -1), 22 * mm),
        ("LEFTPADDING", (0, 0), (-1, -1), 12 * mm),
        ("RIGHTPADDING", (0, 0), (-1, -1), 12 * mm),
        ("LINEBELOW", (0, -1), (-1, -1), 4, GOLD_400),
    ]))
    story.append(cover_box)
    story.append(Spacer(1, 10 * mm))

    # Cover highlights grid
    highlights = [
        ["Core Accounting", "Double-entry Journal, Chart of Accounts, Multi-Currency Banking, Bank Reconciliation, Fixed Assets"],
        ["Sales & Purchasing", "Catalog, Branded Quotes → 1-Click Invoices, Partial Payments, Credit Notes, Recurring Schedules, Bills & POs"],
        ["Statutory Payroll & Tax", "UK HMRC PAYE 2026/27 (P32 & RTI FPS), Nigeria Tax Act 2025, UK 9-Box MTD VAT & Nigeria FIRS VAT"],
        ["Governance & Branding", "Custom Logo & Color Themes, Period Locks, Immutable SHA-256 Audit Trail & Full-Org Admin Backup ZIP"],
    ]
    hl_tbl = Table(
        [[Paragraph(f"<b>{escape(k)}</b>", st["tip"]), Paragraph(escape(v), st["summary"])] for k, v in highlights],
        colWidths=[42 * mm, doc.width - 42 * mm],
    )
    hl_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), BG_LIGHT),
        ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
        ("LINEBELOW", (0, 0), (-1, -2), 0.4, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(hl_tbl)
    story.append(Spacer(1, 8 * mm))

    # Table of Contents on Cover/Page 1-2
    story.append(Paragraph("Contents at a Glance", st["toc_title"]))
    toc_rows = []
    for ch in GUIDE_CHAPTERS:
        toc_rows.append([
            Paragraph(f"<b>{ch['number']}</b>", st["eyebrow"]),
            Paragraph(f"<b>{escape(ch['title'])}</b>", st["toc_item"]),
            Paragraph(escape(ch["eyebrow"]), st["tip"]),
        ])
    toc_tbl = Table(toc_rows, colWidths=[12 * mm, doc.width - 54 * mm, 42 * mm])
    toc_tbl.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -1), 0.35, BORDER),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.append(toc_tbl)
    story.append(PageBreak())

    # ---- Chapters ----
    for idx, ch in enumerate(GUIDE_CHAPTERS):
        story.append(Paragraph(f"CHAPTER {ch['number']}  ·  {escape(ch['eyebrow'].upper())}", st["eyebrow"]))
        story.append(Paragraph(escape(ch["title"]), st["ch_title"]))
        story.append(Paragraph(escape(ch["summary"]), st["summary"]))

        for step_num, step_text in enumerate(ch["steps"], start=1):
            story.append(Paragraph(f"<b>{step_num}.</b> {escape(step_text)}", st["step"]))

        if ch.get("tip"):
            tip_tbl = Table(
                [[Paragraph(f"<b>Pro Tip:</b> {escape(ch['tip'])}", st["tip"])]],
                colWidths=[doc.width],
            )
            tip_tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), GOLD_100),
                ("LINEBEFORE", (0, 0), (0, -1), 3, GOLD_400),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ("LEFTPADDING", (0, 0), (-1, -1), 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]))
            story.append(Spacer(1, 3 * mm))
            story.append(tip_tbl)
            story.append(Spacer(1, 5 * mm))

        if ch.get("image"):
            shot = _framed_screenshot(
                os.path.join(static_guide_dir, ch["image"]),
                ch.get("caption", ""),
                doc.width,
                st,
            )
            if shot:
                story.append(shot)

        if ch.get("image_extra"):
            shot2 = _framed_screenshot(
                os.path.join(static_guide_dir, ch["image_extra"]),
                ch.get("caption_extra", ""),
                doc.width,
                st,
            )
            if shot2:
                story.append(shot2)

        if idx < len(GUIDE_CHAPTERS) - 1:
            story.append(PageBreak())

    def _draw_page_chrome(canvas, doc_obj):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(margin, 10 * mm, f"{app_name} Official User Guide — {company_name}")
        canvas.drawRightString(A4[0] - margin, 10 * mm, f"Page {doc_obj.page}")
        canvas.restoreState()

    doc.build(story, onFirstPage=_draw_page_chrome, onLaterPages=_draw_page_chrome)
    buf.seek(0)
    return buf
