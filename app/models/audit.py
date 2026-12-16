"""Workspace-wide immutable Audit Trail with per-organisation SHA-256 hash chaining.

Every sensitive action across Accounting, Invoicing, Purchasing, Payroll, Assets,
Banking, Auth/Users, Period Lock, and Admin Backups appends a row to `audit_logs`.
There are deliberately no update or delete routes for audit logs; each row's
`current_hash` commits to `previous_hash` plus the immutable payload fields so
an Administrator or Auditor can cryptographically verify that no log entry has
been altered or deleted.
"""
import hashlib
import json
import uuid
from datetime import datetime

from flask import has_request_context, request
from flask_login import current_user
from sqlalchemy.dialects.postgresql import UUID

from app.extensions import db
from app.models.tenant import TenantScopedMixin

AUDIT_MODULES = [
    "Auth",
    "Users",
    "Accounting",
    "Invoicing",
    "Purchasing",
    "Payroll",
    "Assets",
    "Banking",
    "Reports",
    "Settings",
    "Backup",
]


class AuditLog(TenantScopedMixin, db.Model):
    __tablename__ = "audit_logs"

    id = db.Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    seq = db.Column(db.Integer, nullable=False, default=1, server_default=db.text("1"), index=True)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow, nullable=False, index=True)
    user_id = db.Column(UUID(as_uuid=True), db.ForeignKey("users.id"), nullable=True)
    username = db.Column(db.String(80), nullable=True)
    user_role = db.Column(db.String(30), nullable=True)
    ip_address = db.Column(db.String(64), nullable=True)

    module = db.Column(db.String(40), nullable=False, index=True)
    action = db.Column(db.String(50), nullable=False, index=True)
    entity_type = db.Column(db.String(60), nullable=True)
    entity_id = db.Column(db.String(80), nullable=True)
    entity_label = db.Column(db.String(200), nullable=True)
    details = db.Column(db.Text, nullable=True)
    changes_json = db.Column(db.Text, nullable=True)

    previous_hash = db.Column(db.String(64), nullable=False)
    current_hash = db.Column(db.String(64), nullable=False)

    user = db.relationship("User", foreign_keys=[user_id])

    @staticmethod
    def compute_hash(
        prev_hash,
        org_id,
        timestamp_str,
        username,
        module,
        action,
        entity_type,
        entity_id,
        details,
        changes_json,
    ):
        payload = "|".join([
            str(prev_hash or ""),
            str(org_id or ""),
            str(timestamp_str or ""),
            str(username or ""),
            str(module or ""),
            str(action or ""),
            str(entity_type or ""),
            str(entity_id or ""),
            str(details or ""),
            str(changes_json or ""),
        ])
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @property
    def changes(self):
        if not self.changes_json:
            return None
        try:
            return json.loads(self.changes_json)
        except Exception:
            return None


def _client_ip():
    if not has_request_context():
        return None
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    return (request.remote_addr or "")[:64] or None


def record_audit(
    module,
    action,
    entity_type=None,
    entity_id=None,
    entity_label=None,
    details=None,
    changes=None,
    org_id=None,
    user=None,
    commit=False,
):
    """Append an immutable, SHA-256 chained audit log entry for the organisation.

    Call before `db.session.commit()` (default `commit=False`) so the audit entry
    is committed atomically with the business transaction, or pass `commit=True`
    for read/download/auth events that don't otherwise write to the DB.
    """
    actor = user
    if actor is None:
        try:
            if current_user and getattr(current_user, "is_authenticated", False):
                actor = current_user
        except Exception:
            actor = None

    tenant_id = org_id or (actor.organization_id if actor else None)
    if not tenant_id:
        return None

    last = (
        AuditLog.query.filter_by(organization_id=tenant_id)
        .order_by(AuditLog.seq.desc())
        .first()
    )
    prev_hash = last.current_hash if last else ("0" * 64)
    next_seq = (last.seq + 1) if last else 1

    ts = datetime.utcnow().replace(microsecond=0)
    ts_str = ts.strftime("%Y-%m-%d %H:%M:%S")
    uname = actor.username if actor else "system"
    urole = actor.role if actor else None
    eid = str(entity_id) if entity_id is not None else None
    c_json = json.dumps(changes, sort_keys=True, default=str) if changes else None

    cur_hash = AuditLog.compute_hash(
        prev_hash=prev_hash,
        org_id=str(tenant_id),
        timestamp_str=ts_str,
        username=uname,
        module=module,
        action=action,
        entity_type=entity_type,
        entity_id=eid,
        details=details,
        changes_json=c_json,
    )

    entry = AuditLog(
        organization_id=tenant_id,
        seq=next_seq,
        timestamp=ts,
        user_id=actor.id if actor else None,
        username=uname,
        user_role=urole,
        ip_address=_client_ip(),
        module=module,
        action=action,
        entity_type=entity_type,
        entity_id=eid,
        entity_label=(str(entity_label)[:200] if entity_label else None),
        details=details,
        changes_json=c_json,
        previous_hash=prev_hash,
        current_hash=cur_hash,
    )
    db.session.add(entry)
    if commit:
        db.session.commit()
    return entry


def verify_org_audit_chain(organization_id):
    """Cryptographically verifies the entire SHA-256 audit chain for an organisation.
    Returns (is_valid: bool, count: int, message: str)."""
    entries = (
        AuditLog.query.filter_by(organization_id=organization_id)
        .order_by(AuditLog.seq.asc())
        .all()
    )
    if not entries:
        return True, 0, "No audit events recorded yet."
    prev_hash = "0" * 64
    for idx, e in enumerate(entries, start=1):
        if e.previous_hash != prev_hash:
            return (
                False,
                len(entries),
                f"Chain break detected at entry #{idx} ({e.module}/{e.action}): previous hash mismatch.",
            )
        ts_str = e.timestamp.strftime("%Y-%m-%d %H:%M:%S") if e.timestamp else ""
        expected = AuditLog.compute_hash(
            prev_hash=prev_hash,
            org_id=str(e.organization_id),
            timestamp_str=ts_str,
            username=e.username,
            module=e.module,
            action=e.action,
            entity_type=e.entity_type,
            entity_id=e.entity_id,
            details=e.details,
            changes_json=e.changes_json,
        )
        if e.current_hash != expected:
            return (
                False,
                len(entries),
                f"Tampering detected at entry #{idx} ({e.module}/{e.action}): SHA-256 hash mismatch.",
            )
        prev_hash = e.current_hash
    return True, len(entries), f"Verified: all {len(entries)} audit log entries are cryptographically intact."
