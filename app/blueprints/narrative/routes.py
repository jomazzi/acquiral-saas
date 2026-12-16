"""Financial & Narrative Report Studio routes (Organisation plan only).

Endpoints:
  GET  /reports/narrative                  — Report Studio list (or Upgrade screen on Starter)
  GET/POST /reports/narrative/new          — Create a new Financial & Narrative Report
  GET/POST /reports/narrative/<id>         — Interactive Editor + Live Ledger Snapshot
  POST /reports/narrative/<id>/ai-draft    — JSON AI / Structured drafting (1 section or all)
  GET  /reports/narrative/<id>/export/docx — Download branded editable Word (.docx)
  POST /reports/narrative/<id>/status      — Transition status (draft / in_review / finalized)
  POST /reports/narrative/<id>/delete      — Delete draft report
"""
from __future__ import annotations

import re
import uuid
from datetime import date, datetime

from flask import (
    Blueprint,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required

from app.billing.access import plan_has_feature
from app.extensions import db
from app.models.accounting import Funder, Project
from app.models.audit import record_audit
from app.models.narrative import NarrativeReport, REPORT_STATUSES
from app.narrative.docx_export import generate_narrative_docx
from app.narrative.service import (
    default_kpi_placeholders,
    draft_narrative_with_ai,
    gather_financial_snapshot,
    report_type_meta,
    report_types_for_org,
    section_schema,
)

narrative_bp = Blueprint("narrative", __name__)


def org_can_use_narrative_reports(org) -> bool:
    """Organisation plan only (plus active 14-day free trial, comped, and demo)."""
    if org is None:
        return False
    if org.is_demo or org.billing_status == "comped":
        return True
    if org.billing_status == "trialing":
        return plan_has_feature(org, "narrative_reports")
    if (org.plan_key or "").lower() == "starter":
        return False
    return plan_has_feature(org, "narrative_reports")


def _parse_uuid(val):
    if not val:
        return None
    if isinstance(val, uuid.UUID):
        return val
    try:
        return uuid.UUID(str(val))
    except (ValueError, TypeError, AttributeError):
        return None


def _parse_date(val, fallback: date) -> date:
    if not val:
        return fallback
    try:
        return datetime.strptime(str(val).strip(), "%Y-%m-%d").date()
    except ValueError:
        return fallback


def _default_quarter_range() -> tuple[date, date]:
    today = date.today()
    q_start_month = ((today.month - 1) // 3) * 3 + 1
    return date(today.year, q_start_month, 1), today


def _slug_filename(title: str, period_end: date) -> str:
    base = re.sub(r"[^A-Za-z0-9]+", "-", (title or "report").strip()).strip("-").lower()
    if not base:
        base = "financial-narrative-report"
    return f"{base[:70]}-{period_end.isoformat()}.docx"


def _require_org_plan_or_gate(json_response: bool = False):
    org = current_user.organization
    if org_can_use_narrative_reports(org):
        return None
    if json_response:
        return jsonify({
            "error": "Financial & Narrative Reports (Word .docx) is available exclusively on the Organisation plan.",
            "upgrade_url": url_for("billing.billing_page"),
        }), 403
    if request.method != "GET":
        flash("Financial & Narrative Reports (Word .docx) requires the Organisation plan.", "warning")
        return redirect(url_for("narrative.list_reports"))
    return render_template(
        "narrative/upgrade_required.html",
        report_types=report_types_for_org(org),
    )


def _is_readonly_auditor() -> bool:
    return (getattr(current_user, "role", "") or "").lower() == "auditor"


def _require_editor_role():
    if _is_readonly_auditor():
        abort(403)


def _extract_kpis_from_form(form) -> list[dict]:
    labels = form.getlist("kpi_label[]")
    targets = form.getlist("kpi_target[]")
    actuals = form.getlist("kpi_actual[]")
    notes = form.getlist("kpi_notes[]")
    rows = []
    for idx, lbl in enumerate(labels):
        lbl_s = (lbl or "").strip()
        if not lbl_s:
            continue
        rows.append({
            "label": lbl_s,
            "target": (targets[idx] if idx < len(targets) else "").strip(),
            "actual": (actuals[idx] if idx < len(actuals) else "").strip(),
            "notes": (notes[idx] if idx < len(notes) else "").strip(),
        })
    return rows


@narrative_bp.route("/reports/narrative")
@login_required
def list_reports():
    gate = _require_org_plan_or_gate()
    if gate is not None:
        return gate
    org = current_user.organization
    reports = NarrativeReport.query.order_by(NarrativeReport.updated_at.desc()).all()
    type_lookup = {r["key"]: r for r in report_types_for_org(org)}
    return render_template(
        "narrative/list.html",
        reports=reports,
        report_types=report_types_for_org(org),
        type_lookup=type_lookup,
    )


@narrative_bp.route("/reports/narrative/new", methods=["GET", "POST"])
@login_required
def new_report():
    gate = _require_org_plan_or_gate()
    if gate is not None:
        return gate
    _require_editor_role()
    org = current_user.organization
    types = report_types_for_org(org)
    projects = Project.query.order_by(Project.name).all()
    funders = Funder.query.order_by(Funder.name).all() if org.is_ngo else []
    default_start, default_end = _default_quarter_range()

    if request.method == "POST":
        report_type = (request.form.get("report_type") or types[0]["key"]).strip()
        valid_keys = {t["key"] for t in types}
        if report_type not in valid_keys:
            report_type = types[0]["key"]
        meta = report_type_meta(report_type, org)

        period_start = _parse_date(request.form.get("period_start"), default_start)
        period_end = _parse_date(request.form.get("period_end"), default_end)
        if period_end < period_start:
            period_start, period_end = period_end, period_start

        title = (request.form.get("title") or "").strip()[:200]
        if not title:
            title = f"{meta['short']} — {period_start.strftime('%b %Y')} to {period_end.strftime('%b %Y')}"

        audience = (request.form.get("audience") or meta["default_audience"]).strip()[:150]
        project_id = _parse_uuid(request.form.get("project_id"))
        funder_id = _parse_uuid(request.form.get("funder_id")) if org.is_ngo else None

        rep = NarrativeReport(
            organization_id=org.id,
            title=title,
            report_type=report_type,
            audience=audience,
            period_start=period_start,
            period_end=period_end,
            project_id=project_id,
            funder_id=funder_id,
            status="draft",
            include_income_statement=bool(request.form.get("include_income_statement")),
            include_balance_sheet=bool(request.form.get("include_balance_sheet")),
            include_cash_flow=bool(request.form.get("include_cash_flow")),
            include_project_summary=bool(request.form.get("include_project_summary")),
            prepared_by=(request.form.get("prepared_by") or current_user.full_name or current_user.username or "").strip()[:120],
            prepared_title=(request.form.get("prepared_title") or ("Finance & Grants Officer" if org.is_ngo else "Finance Manager")).strip()[:120],
            approved_by=(request.form.get("approved_by") or "").strip()[:120],
            approved_title=(request.form.get("approved_title") or ("Executive Director / Trustee" if org.is_ngo else "Managing Director")).strip()[:120],
            created_by_user_id=current_user.id,
        )

        # Optional: auto-draft initial narrative sections immediately on creation
        if request.form.get("auto_draft_now"):
            snap = gather_financial_snapshot(org, period_start, period_end, project_id, funder_id)
            initial_notes = (request.form.get("initial_notes") or "").strip()
            drafted = draft_narrative_with_ai(org, rep, snap, section_key=None, notes=initial_notes)
            for k, v in drafted["sections"].items():
                if hasattr(rep, k):
                    setattr(rep, k, v)

        db.session.add(rep)
        db.session.flush()
        record_audit(
            module="Reports",
            action="create_narrative_report",
            entity_type="NarrativeReport",
            entity_id=str(rep.id),
            entity_label=rep.title,
            details=f"Created {meta['short']} ({period_start.isoformat()} to {period_end.isoformat()})",
        )
        db.session.commit()
        flash("Report created. Review or refine your narrative below, then download the editable Word (.docx) document.", "success")
        return redirect(url_for("narrative.edit_report", report_id=rep.id))

    return render_template(
        "narrative/new.html",
        report_types=types,
        projects=projects,
        funders=funders,
        default_start=default_start.isoformat(),
        default_end=default_end.isoformat(),
    )


@narrative_bp.route("/reports/narrative/<uuid:report_id>", methods=["GET", "POST"])
@login_required
def edit_report(report_id):
    gate = _require_org_plan_or_gate()
    if gate is not None:
        return gate
    org = current_user.organization
    rep = NarrativeReport.query.filter_by(id=report_id).first_or_404()
    types = report_types_for_org(org)
    projects = Project.query.order_by(Project.name).all()
    funders = Funder.query.order_by(Funder.name).all() if org.is_ngo else []

    if request.method == "POST":
        _require_editor_role()
        if rep.is_finalized:
            flash("This report is finalized. Reopen it to Draft first to make edits.", "warning")
            return redirect(url_for("narrative.edit_report", report_id=rep.id))

        rep.title = (request.form.get("title") or rep.title).strip()[:200] or rep.title
        rep.audience = (request.form.get("audience") or "").strip()[:150]
        p_start = _parse_date(request.form.get("period_start"), rep.period_start)
        p_end = _parse_date(request.form.get("period_end"), rep.period_end)
        if p_end < p_start:
            p_start, p_end = p_end, p_start
        rep.period_start = p_start
        rep.period_end = p_end
        rep.project_id = _parse_uuid(request.form.get("project_id"))
        rep.funder_id = _parse_uuid(request.form.get("funder_id")) if org.is_ngo else None

        rep.include_income_statement = bool(request.form.get("include_income_statement"))
        rep.include_balance_sheet = bool(request.form.get("include_balance_sheet"))
        rep.include_cash_flow = bool(request.form.get("include_cash_flow"))
        rep.include_project_summary = bool(request.form.get("include_project_summary"))

        for sec in section_schema(org.is_sme):
            key = sec["key"]
            setattr(rep, key, (request.form.get(key) or "").strip())

        rep.kpis = _extract_kpis_from_form(request.form)
        rep.prepared_by = (request.form.get("prepared_by") or "").strip()[:120]
        rep.prepared_title = (request.form.get("prepared_title") or "").strip()[:120]
        rep.approved_by = (request.form.get("approved_by") or "").strip()[:120]
        rep.approved_title = (request.form.get("approved_title") or "").strip()[:120]
        rep.updated_at = datetime.utcnow()

        record_audit(
            module="Reports",
            action="update_narrative_report",
            entity_type="NarrativeReport",
            entity_id=str(rep.id),
            entity_label=rep.title,
            details=f"Saved narrative report draft ({rep.period_start.isoformat()} to {rep.period_end.isoformat()})",
        )
        db.session.commit()

        if request.form.get("save_and_export") == "1":
            return redirect(url_for("narrative.export_docx", report_id=rep.id))

        flash("Report draft saved.", "success")
        return redirect(url_for("narrative.edit_report", report_id=rep.id))

    snap = gather_financial_snapshot(org, rep.period_start, rep.period_end, rep.project_id, rep.funder_id)
    kpi_rows = rep.kpis if rep.kpis else default_kpi_placeholders(org.is_sme)

    return render_template(
        "narrative/editor.html",
        report=rep,
        snap=snap,
        sections=section_schema(org.is_sme),
        type_meta=report_type_meta(rep.report_type, org),
        report_types=types,
        projects=projects,
        funders=funders,
        kpi_rows=kpi_rows,
        can_edit=(not _is_readonly_auditor()) and (not rep.is_finalized) and (not org.is_demo),
    )


@narrative_bp.route("/reports/narrative/<uuid:report_id>/ai-draft", methods=["POST"])
@login_required
def ai_draft(report_id):
    gate = _require_org_plan_or_gate(json_response=True)
    if gate is not None:
        return gate
    _require_editor_role()
    org = current_user.organization
    rep = NarrativeReport.query.filter_by(id=report_id).first_or_404()
    if rep.is_finalized:
        return jsonify({"error": "Reopen this finalized report to Draft before regenerating text."}), 400

    payload = request.get_json(silent=True) or {}
    section_key = (payload.get("section_key") or "").strip() or None
    notes = str(payload.get("notes") or "").strip()[:3000]

    snap = gather_financial_snapshot(org, rep.period_start, rep.period_end, rep.project_id, rep.funder_id)
    result = draft_narrative_with_ai(org, rep, snap, section_key=section_key, notes=notes)
    return jsonify(result), 200


@narrative_bp.route("/reports/narrative/<uuid:report_id>/export/docx")
@login_required
def export_docx(report_id):
    gate = _require_org_plan_or_gate()
    if gate is not None:
        return gate
    org = current_user.organization
    rep = NarrativeReport.query.filter_by(id=report_id).first_or_404()
    snap = gather_financial_snapshot(org, rep.period_start, rep.period_end, rep.project_id, rep.funder_id)
    buf = generate_narrative_docx(org, rep, snap)

    if not org.is_demo:
        try:
            record_audit(
                module="Reports",
                action="export_narrative_docx",
                entity_type="NarrativeReport",
                entity_id=str(rep.id),
                entity_label=rep.title,
                details=f"Exported editable Word (.docx) report for {rep.period_start.isoformat()} to {rep.period_end.isoformat()}",
            )
            db.session.commit()
        except Exception:
            db.session.rollback()

    return send_file(
        buf,
        mimetype="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        as_attachment=True,
        download_name=_slug_filename(rep.title, rep.period_end),
    )


@narrative_bp.route("/reports/narrative/<uuid:report_id>/status", methods=["POST"])
@login_required
def update_status(report_id):
    gate = _require_org_plan_or_gate()
    if gate is not None:
        return gate
    _require_editor_role()
    rep = NarrativeReport.query.filter_by(id=report_id).first_or_404()
    new_status = (request.form.get("status") or "").strip().lower()
    if new_status not in REPORT_STATUSES:
        flash("Invalid report status.", "error")
        return redirect(url_for("narrative.edit_report", report_id=rep.id))

    old_status = rep.status
    rep.status = new_status
    rep.finalized_at = datetime.utcnow() if new_status == "finalized" else None
    rep.updated_at = datetime.utcnow()
    record_audit(
        module="Reports",
        action="status_narrative_report",
        entity_type="NarrativeReport",
        entity_id=str(rep.id),
        entity_label=rep.title,
        details=f"Changed report status from {old_status} to {new_status}",
    )
    db.session.commit()
    flash(f"Report status updated to {new_status.replace('_', ' ').title()}.", "success")
    return redirect(url_for("narrative.edit_report", report_id=rep.id))


@narrative_bp.route("/reports/narrative/<uuid:report_id>/delete", methods=["POST"])
@login_required
def delete_report(report_id):
    gate = _require_org_plan_or_gate()
    if gate is not None:
        return gate
    _require_editor_role()
    rep = NarrativeReport.query.filter_by(id=report_id).first_or_404()
    if rep.is_finalized:
        flash("Finalized reports cannot be deleted. Reopen to Draft first if needed.", "warning")
        return redirect(url_for("narrative.edit_report", report_id=rep.id))

    title = rep.title
    rid = str(rep.id)
    db.session.delete(rep)
    record_audit(
        module="Reports",
        action="delete_narrative_report",
        entity_type="NarrativeReport",
        entity_id=rid,
        entity_label=title,
        details=f"Deleted draft narrative report '{title}'",
    )
    db.session.commit()
    flash(f"Deleted draft report '{title}'.", "success")
    return redirect(url_for("narrative.list_reports"))
