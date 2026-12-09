"""Governance blueprint:
  - /audit-trail: Immutable SHA-256 Audit Trail (Admin & Auditor) + CSV/Excel/PDF exports
  - /settings/governance: Admin-only Period Lock (Closing Date), Workspace Mode (NGO/SME),
    Full Organisation Backup (.zip), and Backup Integrity Verifier.
"""
import csv
import io
import os
from datetime import date, datetime

from flask import (
    Blueprint, Response, current_app, flash, redirect, render_template,
    request, send_file, url_for, abort,
)
from flask_login import current_user, login_required
from sqlalchemy import or_

from app.branding import BrandingUploadError, delete_org_logo, logo_path, save_org_logo
from app.decorators import admin_required
from app.extensions import db
from app.governance.backup import build_org_backup_zip, verify_backup_zip
from app.models.audit import AUDIT_MODULES, AuditLog, record_audit, verify_org_audit_chain
from app.models.tenant import BRAND_THEMES, ORG_TYPES, User, sanitize_hex_color
from app.reports.excel_export import generate_report_excel
from app.reports.pdf_export import generate_report_pdf

governance_bp = Blueprint("governance", __name__)


def _require_admin_or_auditor():
    if not (current_user.is_admin or current_user.is_auditor):
        abort(403)


def _filtered_audit_query():
    org_id = current_user.organization_id
    q = AuditLog.query.filter_by(organization_id=org_id)

    module = (request.args.get("module") or "").strip()
    username = (request.args.get("username") or "").strip()
    action = (request.args.get("action") or "").strip()
    search = (request.args.get("q") or "").strip()
    start_raw = (request.args.get("start") or "").strip()
    end_raw = (request.args.get("end") or "").strip()

    if module:
        q = q.filter(AuditLog.module == module)
    if username:
        q = q.filter(AuditLog.username == username)
    if action:
        q = q.filter(AuditLog.action == action)
    if start_raw:
        try:
            d = datetime.strptime(start_raw, "%Y-%m-%d")
            q = q.filter(AuditLog.timestamp >= d)
        except ValueError:
            pass
    if end_raw:
        try:
            d = datetime.strptime(end_raw, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
            q = q.filter(AuditLog.timestamp <= d)
        except ValueError:
            pass
    if search:
        like = f"%{search}%"
        q = q.filter(
            or_(
                AuditLog.details.ilike(like),
                AuditLog.entity_label.ilike(like),
                AuditLog.entity_type.ilike(like),
                AuditLog.action.ilike(like),
                AuditLog.username.ilike(like),
            )
        )
    filters = {
        "module": module, "username": username, "action": action,
        "q": search, "start": start_raw, "end": end_raw,
    }
    return q.order_by(AuditLog.seq.desc()), filters


@governance_bp.route("/audit-trail")
@login_required
def audit_trail():
    _require_admin_or_auditor()
    org_id = current_user.organization_id
    query, filters = _filtered_audit_query()
    logs = query.limit(250).all()
    chain_ok, total_chain_count, chain_msg = verify_org_audit_chain(org_id)
    users = User.query.filter_by(organization_id=org_id).order_by(User.username).all()
    return render_template(
        "governance/audit_trail.html",
        logs=logs,
        filters=filters,
        modules=AUDIT_MODULES,
        users=users,
        chain_ok=chain_ok,
        total_chain_count=total_chain_count,
        chain_msg=chain_msg,
    )


@governance_bp.route("/audit-trail/export/<fmt>")
@login_required
def audit_trail_export(fmt):
    _require_admin_or_auditor()
    org = current_user.organization
    query, _ = _filtered_audit_query()
    logs = query.limit(2000).all()

    headers = ["Timestamp (UTC)", "User", "Role", "IP", "Module", "Action", "Record", "Details", "Hash"]
    rows = [
        [
            l.timestamp.strftime("%Y-%m-%d %H:%M:%S") if l.timestamp else "",
            l.username or "system",
            l.user_role or "",
            l.ip_address or "",
            l.module,
            l.action,
            l.entity_label or l.entity_type or "",
            l.details or "",
            (l.current_hash[:12] + "...") if l.current_hash else "",
        ]
        for l in logs
    ]
    subtitle = f"Immutable SHA-256 Audit Trail — Exported {date.today().strftime('%d %b %Y')} ({len(logs)} entries)"

    if fmt == "csv":
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(headers)
        for l in logs:
            w.writerow([
                l.timestamp.strftime("%Y-%m-%d %H:%M:%S") if l.timestamp else "",
                l.username or "system", l.user_role or "", l.ip_address or "",
                l.module, l.action, l.entity_label or l.entity_type or "",
                l.details or "", l.current_hash or "",
            ])
        return Response(
            out.getvalue(),
            mimetype="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="audit-trail-{date.today().isoformat()}.csv"'},
        )
    if fmt == "xlsx":
        buf = generate_report_excel("Audit Trail", subtitle, headers, rows, org_name=org.name)
        return send_file(
            buf,
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            as_attachment=True,
            download_name=f"audit-trail-{date.today().isoformat()}.xlsx",
        )
    if fmt == "pdf":
        orientation = request.args.get("orientation", "").strip().lower() or "landscape"
        buf = generate_report_pdf("Audit Trail", subtitle, headers, rows, org_name=org.name, orientation=orientation)
        return send_file(
            buf,
            mimetype="application/pdf",
            as_attachment=True,
            download_name=f"audit-trail-{date.today().isoformat()}.pdf",
        )
    flash("Unknown export format.", "error")
    return redirect(url_for("governance.audit_trail"))


@governance_bp.route("/settings/governance", methods=["GET"])
@login_required
@admin_required
def governance_settings():
    org = current_user.organization
    backup_history = (
        AuditLog.query.filter_by(organization_id=org.id, module="Backup")
        .order_by(AuditLog.timestamp.desc())
        .limit(20)
        .all()
    )
    chain_ok, total_chain_count, chain_msg = verify_org_audit_chain(org.id)
    return render_template(
        "governance/settings.html",
        org=org,
        org_types=ORG_TYPES,
        backup_history=backup_history,
        chain_ok=chain_ok,
        total_chain_count=total_chain_count,
        chain_msg=chain_msg,
        verify_result=None,
    )


@governance_bp.route("/settings/governance/period-lock", methods=["POST"])
@login_required
@admin_required
def update_period_lock():
    org = current_user.organization
    if org.is_demo:
        abort(403)
    action = request.form.get("action", "set")
    old_date = org.books_locked_until.isoformat() if org.books_locked_until else None

    if action == "clear":
        org.books_locked_until = None
        record_audit(
            "Settings", "period_unlocked",
            entity_type="Organization", entity_id=org.id, entity_label=org.name,
            details=f"Cleared accounting period lock (was locked through {old_date or 'none'}).",
            changes={"before": {"books_locked_until": old_date}, "after": {"books_locked_until": None}},
        )
        db.session.commit()
        flash("Accounting period lock removed. All dates are now open for posting.", "success")
        return redirect(url_for("governance.governance_settings"))

    raw = (request.form.get("books_locked_until") or "").strip()
    if not raw:
        flash("Select a closing date to lock the books.", "error")
        return redirect(url_for("governance.governance_settings"))
    try:
        new_lock = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        flash("Invalid date format.", "error")
        return redirect(url_for("governance.governance_settings"))

    org.books_locked_until = new_lock
    record_audit(
        "Settings", "period_locked",
        entity_type="Organization", entity_id=org.id, entity_label=org.name,
        details=f"Locked accounting books through {new_lock.isoformat()}.",
        changes={"before": {"books_locked_until": old_date}, "after": {"books_locked_until": new_lock.isoformat()}},
    )
    db.session.commit()
    flash(f"Books locked through {new_lock.strftime('%d %b %Y')}. Entries on or before this date are now protected.", "success")
    return redirect(url_for("governance.governance_settings"))


@governance_bp.route("/settings/governance/org-mode", methods=["POST"])
@login_required
@admin_required
def update_org_mode():
    org = current_user.organization
    if org.is_demo:
        abort(403)
    new_type = (request.form.get("org_type") or "ngo").strip().lower()
    if new_type not in ORG_TYPES:
        flash("Invalid organisation mode.", "error")
        return redirect(url_for("governance.governance_settings"))
    old_type = org.org_type or "ngo"
    org.org_type = new_type
    record_audit(
        "Settings", "org_mode_changed",
        entity_type="Organization", entity_id=org.id, entity_label=org.name,
        details=f"Switched workspace mode from {old_type.upper()} to {new_type.upper()}.",
        changes={"before": {"org_type": old_type}, "after": {"org_type": new_type}},
    )
    db.session.commit()
    flash(f"Workspace mode updated to {org.org_type_label}.", "success")
    return redirect(url_for("governance.governance_settings"))


@governance_bp.route("/settings/governance/backup/download", methods=["POST"])
@login_required
@admin_required
def download_backup():
    org = current_user.organization
    if org.is_demo:
        abort(403)
    password = request.form.get("admin_password") or ""
    if not current_user.check_password(password):
        flash("Incorrect password. Confirm your Administrator password to download a full backup.", "error")
        return redirect(url_for("governance.governance_settings"))

    zip_buf, manifest = build_org_backup_zip(
        org=org,
        exported_by_username=current_user.username,
        app_instance=current_app._get_current_object(),
    )
    record_audit(
        "Backup", "backup_downloaded",
        entity_type="Organization", entity_id=org.id, entity_label=org.name,
        details=(
            f"Downloaded full organisation backup ZIP ({manifest['total_records']} records, "
            f"{manifest['attachments_included']} attachment(s))."
        ),
        changes={"total_records": manifest["total_records"], "attachments": manifest["attachments_included"]},
        commit=True,
    )
    ts = datetime.utcnow().strftime("%Y%m%d_%H%M")
    filename = f"acquiral-backup-{org.slug}-{ts}.zip"
    return send_file(zip_buf, mimetype="application/zip", as_attachment=True, download_name=filename)


@governance_bp.route("/settings/governance/backup/verify", methods=["POST"])
@login_required
@admin_required
def verify_backup():
    org = current_user.organization
    uploaded = request.files.get("backup_file")
    if not uploaded or not uploaded.filename:
        flash("Choose a .zip backup archive to verify.", "error")
        return redirect(url_for("governance.governance_settings"))
    ok, msg, manifest = verify_backup_zip(uploaded.read())
    backup_history = (
        AuditLog.query.filter_by(organization_id=org.id, module="Backup")
        .order_by(AuditLog.timestamp.desc())
        .limit(20)
        .all()
    )
    chain_ok, total_chain_count, chain_msg = verify_org_audit_chain(org.id)
    return render_template(
        "governance/settings.html",
        org=org,
        org_types=ORG_TYPES,
        backup_history=backup_history,
        chain_ok=chain_ok,
        total_chain_count=total_chain_count,
        chain_msg=chain_msg,
        verify_result={"ok": ok, "message": msg, "manifest": manifest},
    )


# ---------------------------------------------------------------------------
# Subscriber Branding & Theme Customization
# ---------------------------------------------------------------------------

@governance_bp.route("/branding/logo")
@login_required
def org_logo():
    """Serves the logged-in organisation's uploaded logo securely (tenant-scoped)."""
    org = current_user.organization
    path = logo_path(current_app._get_current_object(), org.id, org.brand_logo_filename)
    if not path or not os.path.isfile(path):
        abort(404)
    ext = path.rsplit(".", 1)[-1].lower()
    mime = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp"}.get(ext, "application/octet-stream")
    resp = send_file(path, mimetype=mime, conditional=True)
    resp.headers["Cache-Control"] = "private, max-age=300"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


@governance_bp.route("/settings/branding")
@login_required
@admin_required
def branding_settings():
    org = current_user.organization
    return render_template(
        "governance/branding.html",
        org=org,
        brand_themes=BRAND_THEMES,
        colors=org.effective_brand_colors,
    )


@governance_bp.route("/settings/branding/update", methods=["POST"])
@login_required
@admin_required
def branding_update():
    org = current_user.organization
    new_name = (request.form.get("org_name") or "").strip()[:200]
    tagline = (request.form.get("brand_tagline") or "").strip()[:160] or None
    theme = (request.form.get("brand_theme") or "navy_gold").strip().lower()
    if theme != "custom" and theme not in BRAND_THEMES:
        theme = "navy_gold"

    if new_name:
        org.name = new_name
    org.brand_tagline = tagline
    org.brand_theme = theme
    if theme == "custom":
        org.brand_primary_color = sanitize_hex_color(request.form.get("brand_primary_color"), "#081B34")
        org.brand_accent_color = sanitize_hex_color(request.form.get("brand_accent_color"), "#D4A017")

    record_audit(
        "Governance", "branding_updated",
        entity_type="Organization", entity_id=org.id, entity_label=org.name,
        details=f"Updated workspace branding (theme={theme}, primary={org.effective_brand_colors['primary']}, accent={org.effective_brand_colors['accent']}).",
    )
    db.session.commit()
    flash("Workspace branding and color theme saved.", "success")
    return redirect(url_for("governance.branding_settings"))


@governance_bp.route("/settings/branding/logo", methods=["POST"])
@login_required
@admin_required
def branding_upload_logo():
    org = current_user.organization
    uploaded = request.files.get("logo_file")
    try:
        stored_name = save_org_logo(current_app._get_current_object(), org.id, uploaded)
    except BrandingUploadError as exc:
        flash(str(exc), "error")
        return redirect(url_for("governance.branding_settings"))

    old_logo = org.brand_logo_filename
    org.brand_logo_filename = stored_name
    record_audit(
        "Governance", "logo_uploaded",
        entity_type="Organization", entity_id=org.id, entity_label=org.name,
        details="Uploaded a custom organisation logo.",
    )
    db.session.commit()
    if old_logo and old_logo != stored_name:
        delete_org_logo(current_app._get_current_object(), org.id, old_logo)
    flash("Organisation logo uploaded and applied across your workspace and PDFs.", "success")
    return redirect(url_for("governance.branding_settings"))


@governance_bp.route("/settings/branding/logo/remove", methods=["POST"])
@login_required
@admin_required
def branding_remove_logo():
    org = current_user.organization
    if org.brand_logo_filename:
        old_logo = org.brand_logo_filename
        org.brand_logo_filename = None
        record_audit(
            "Governance", "logo_removed",
            entity_type="Organization", entity_id=org.id, entity_label=org.name,
            details="Removed custom organisation logo (reverted to default).",
        )
        db.session.commit()
        delete_org_logo(current_app._get_current_object(), org.id, old_logo)
        flash("Custom logo removed.", "success")
    return redirect(url_for("governance.branding_settings"))


@governance_bp.route("/settings/branding/reset", methods=["POST"])
@login_required
@admin_required
def branding_reset():
    org = current_user.organization
    org.brand_theme = "navy_gold"
    org.brand_primary_color = None
    org.brand_accent_color = None
    record_audit(
        "Governance", "branding_reset",
        entity_type="Organization", entity_id=org.id, entity_label=org.name,
        details="Reset workspace color theme to Acquiral Classic (Navy & Gold).",
    )
    db.session.commit()
    flash("Color theme reset to Acquiral Classic.", "success")
    return redirect(url_for("governance.branding_settings"))


# ---------------------------------------------------------------------------
# Official Illustrated User Guide, PDF Manual & Video Walkthrough
# ---------------------------------------------------------------------------

@governance_bp.route("/guide")
def user_guide():
    """Interactive illustrated User Guide & embedded HD video walkthrough (all users)."""
    from app.guide_content import GUIDE_CHAPTERS

    video_path = os.path.join(current_app.static_folder, "guide", "acquiral_walkthrough.mp4")
    has_video = os.path.isfile(video_path)
    return render_template(
        "governance/user_guide.html",
        chapters=GUIDE_CHAPTERS,
        has_video=has_video,
    )


@governance_bp.route("/guide/pdf")
def user_guide_pdf_download():
    """Serves the official illustrated Acquiral User Guide PDF manual."""
    from app.pdf.user_guide_pdf import generate_user_guide_pdf

    guide_img_dir = os.path.join(current_app.static_folder, "guide")
    buf = generate_user_guide_pdf(guide_img_dir)
    return send_file(
        buf,
        mimetype="application/pdf",
        as_attachment=True,
        download_name="Acquiral_User_Guide.pdf",
    )
